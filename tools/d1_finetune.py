"""Fine-tune d1-2B with LoRA on one LightGBM cross-validation fold.

The run reuses the d1.2-ultra reference sample (every train/validation event
with 50 seeded profiles) and the fold assignment of a recorded LightGBM run, so
the held-out pairs are the ones LightGBM scored out of fold. Training groups are
split once more: a seeded share of groups (``--dev-share``) is held back to fit
the softmax temperature and is never trained on. Labels are rule-derived silver
labels (``constraint_rule``); constraints never enter the model input.

Steps, each written under ``--output-dir``:

1. ``base``: score the untrained model on the dev and test events.
2. ``train``: one LoRA pass over the remaining training events, checkpointed so
   an interrupted run resumes where it stopped.
3. ``trained``: score the dev and test events again, fit the temperature on dev,
   and write metrics next to LightGBM's out-of-fold scores on the same pairs.

    uv run --extra ml --extra decision-train python tools/d1_finetune.py --mode human

Predictions store IDs, labels, and option scores, never notice text.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from random import Random

import numpy as np
import torch
import torch.nn.functional as F
from sklearn.metrics import f1_score
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.llm import json_sha256
from smartnotice.labeling.pairs import build_pairs
from smartnotice.modeling.applicability_features import build_inputs
from smartnotice.modeling.decision_reference import LABELS, build_request
from smartnotice.modeling.lexicon import DEFAULT_LEXICON_PATH, load_lexicon
from smartnotice.preprocessing.split import DEFAULT_SEED
from smartnotice.schemas import Annotation, Notice, Profile

MODEL_ID = "LiquidAI/d1-2B"
REVISION = "a6bce774e6dde338dcc3036ceb5d91f78bf4c19e"
SERVED_TEMPERATURE = 1.337398453966105  # the revision's calibration.json default
POOL = ("train", "validation")
DEFAULT_SPLIT = Path("data/annotations/split_65_15_20_v3_3_2026-11-15")
DEFAULT_SAMPLE = Path("data/raw/decision/d1.2-ultra-v2-50profiles-2026-11-26")
DEFAULT_RUNS = Path("reports/generated/applicability-runs")


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: dict) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def git_state() -> dict:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], encoding="utf-8").strip()
    return {"git_commit": commit, "git_dirty": bool(dirty)}


# ---------------------------------------------------------------- data


def load_events(args: argparse.Namespace) -> tuple[list[dict], dict]:
    """Every sampled event as one v2 request with its profiles' silver labels."""
    hashes = {
        f"{split}/{name}": file_sha256(args.split_dir / split / name)
        for split in POOL
        for name in ("notices.jsonl", "annotations.jsonl")
    }
    notices = [
        Notice.model_validate(r)
        for split in POOL
        for r in read_jsonl(args.split_dir / split / "notices.jsonl")
    ]
    annotations = [
        Annotation.model_validate(r)
        for split in POOL
        for r in read_jsonl(args.split_dir / split / "annotations.jsonl")
    ]
    record = json.loads((args.sample_dir / "sample.record.json").read_text(encoding="utf-8"))
    if hashes != {k: v for k, v in record["inputs_sha256"].items() if k in hashes}:
        raise ValueError("split inputs changed since the reference sample was drawn")
    rows = read_jsonl(args.sample_dir / "sample.jsonl")
    profiles = [Profile.model_validate(r) for r in read_jsonl(args.sample_dir / "profiles.jsonl")]
    if json_sha256([p.model_dump(mode="json") for p in profiles]) != record["profile_set_sha256"]:
        raise ValueError("profiles.jsonl does not match the sample record")
    wanted = {(r["doc_id"], r["event_id"], r["profile_id"]): r for r in rows}
    chosen = [
        p
        for p in build_pairs(notices, annotations, profiles)
        if (p["doc_id"], p["event_id"], p["profile_id"]) in wanted
    ]
    if len(chosen) != len(wanted) or any(
        wanted[(p["doc_id"], p["event_id"], p["profile_id"])]["label"] != p["label"] for p in chosen
    ):
        raise ValueError("rebuilt pairs do not match the sample labels")
    lexicon, lexicon_sha = load_lexicon(DEFAULT_LEXICON_PATH)
    by_event = defaultdict(list)
    for item in build_inputs(chosen, notices, annotations, args.mode):
        by_event[(item.doc_id, item.event_id)].append(item)
    events = []
    for (doc_id, event_id), items in sorted(by_event.items()):
        payload, names = build_request(MODEL_ID, items, lexicon, "v2")
        keys = list(payload["questions"])
        first = wanted[(doc_id, event_id, names[keys[0]])]
        events.append(
            {
                "doc_id": doc_id,
                "event_id": event_id,
                "group_id": first["group_id"],
                "source_type": first["source_type"],
                "state": payload["state"],
                "questions": [payload["questions"][k] for k in keys],
                "profile_ids": [names[k] for k in keys],
                "labels": [wanted[(doc_id, event_id, names[k])]["label"] for k in keys],
            }
        )
    provenance = {
        "split_inputs_sha256": hashes,
        "sample_sha256": file_sha256(args.sample_dir / "sample.jsonl"),
        "profile_set_sha256": record["profile_set_sha256"],
        "lexicon_sha256": lexicon_sha,
    }
    return events, provenance


def assign(events: list[dict], args: argparse.Namespace) -> dict[str, list[dict]]:
    """Test events from the LightGBM fold; dev groups drawn from the rest."""
    folds = {r["group_id"]: r["fold"] for r in read_jsonl(args.folds) if r["seed"] == args.seed}
    missing = {e["group_id"] for e in events} - set(folds)
    if missing:
        raise ValueError(f"{len(missing)} sample groups have no fold in {args.folds}")
    train_groups = sorted({e["group_id"] for e in events if folds[e["group_id"]] != args.fold})
    dev_groups = set(
        Random(args.seed).sample(train_groups, round(len(train_groups) * args.dev_share))
    )
    parts = {"train": [], "dev": [], "test": []}
    for e in events:
        if folds[e["group_id"]] == args.fold:
            parts["test"].append(e)
        elif e["group_id"] in dev_groups:
            parts["dev"].append(e)
        else:
            parts["train"].append(e)
    if args.limit_events:
        rng = Random(args.seed)
        parts = {k: rng.sample(v, min(len(v), args.limit_events)) for k, v in parts.items()}
    return parts


# ---------------------------------------------------------------- model


def remote_module(model, name: str):
    package = type(model).__module__.rsplit(".", 1)[0]
    return sys.modules[f"{package}.{name}"]


def load_model(args: argparse.Namespace, *, fp16: bool = False):
    """Load D1 and inject LoRA, with FP32 trainable weights on the FP16 path."""
    from peft import LoraConfig, inject_adapter_in_model
    from transformers import AutoModel

    model = AutoModel.from_pretrained(
        MODEL_ID,
        revision=REVISION,
        trust_remote_code=True,
        dtype=torch.float16 if fp16 else torch.bfloat16,
    ).to("cuda")
    if args.no_flash:
        remote_module(model, "attention")._fused = lambda q: False
    # LoRA before the engine: the engine fuses plain linears, not LoRA ones.
    leaves = sorted(
        {
            n.rsplit(".", 1)[-1]
            for n, m in model.named_modules()
            if isinstance(m, torch.nn.Linear) and "language_model" in n and "lm_head" not in n
        }
    )
    config = LoraConfig(
        r=args.rank,
        lora_alpha=args.rank,
        lora_dropout=0.0,
        target_modules=rf".*language_model.*\.({'|'.join(leaves)})$",
    )
    model = inject_adapter_in_model(config, model)
    for name, p in model.named_parameters():
        p.requires_grad = "lora_" in name
        if fp16 and p.requires_grad:
            p.data = p.data.float()
    engine = model.engine
    engine.set_size = args.set_size
    groups = {}  # option token groups for a three-label choice question

    def option_ids(question) -> list[list[int]]:
        key = tuple(question.criteria)
        if key not in groups:
            groups[key] = remote_module(model, "prompt").readout_ids(engine.tokenizer, question)
        return groups[key]

    return model, engine, option_ids, leaves


def option_scores(engine, option_ids, requests: list[tuple]) -> list[list[torch.Tensor]]:
    """Each request's questions' option scores: the best log-probability of each option's code
    at its answer slot, before temperature, as `readout` reads them."""
    seqs = engine._sequences(requests, set_size=engine.set_size)
    out: list[list] = [[None] * len(qs) for _, qs, _ in requests]
    for batch in engine._batches(seqs):
        slots = []
        for row, b in enumerate(batch):
            i, first = seqs[b][:2]
            for k, ends in enumerate(seqs[b][5]):
                slots.append((row, (i, first + k), requests[i][1][first + k], ends[0]))
        logz, _ = engine._slot_logits(seqs, batch, slots, None)
        for j, (_, (i, k), q, _) in enumerate(slots):
            out[i][k] = torch.stack([logz[j, g].max() for g in option_ids(q)])
    return out


def score_events(engine, option_ids, events: list[dict], path: Path, budget: int) -> list[dict]:
    """Score every profile of `events` and write one row per pair.

    `budget` caps the padded tokens in one forward pass. A 6 GB card spills into
    shared system memory at 8,192, which halves the scoring speed.
    """
    engine.model.eval()
    engine.token_budget = budget
    rows = []
    with torch.inference_mode():
        for start in range(0, len(events), 8):
            chunk = events[start : start + 8]
            requests = [(e["state"], engine_questions(engine, e), []) for e in chunk]
            for e, scores in zip(chunk, option_scores(engine, option_ids, requests), strict=True):
                for pid, label, s in zip(e["profile_ids"], e["labels"], scores, strict=True):
                    rows.append(
                        {
                            "doc_id": e["doc_id"],
                            "event_id": e["event_id"],
                            "profile_id": pid,
                            "source_type": e["source_type"],
                            "label": label,
                            "scores": [round(float(x), 6) for x in s],
                        }
                    )
    write_jsonl(path, rows)
    torch.cuda.empty_cache()
    return rows


_ASKED: dict[int, list] = {}


def engine_questions(engine, event: dict) -> list:
    key = id(event)
    if key not in _ASKED:
        named = {f"q{i}": q for i, q in enumerate(event["questions"], 1)}
        _ASKED[key] = list(engine.named(named).values())
    return _ASKED[key]


# ---------------------------------------------------------------- training


def units(events: list[dict], set_size: int, seed: int) -> list[tuple[int, list[int]]]:
    """Training sequences: each event's profiles shuffled into near-equal sets."""
    rng = Random(seed)
    out = []
    for index, e in enumerate(events):
        order = list(range(len(e["questions"])))
        rng.shuffle(order)
        parts = math.ceil(len(order) / set_size)
        out += [(index, order[p::parts]) for p in range(parts)]
    rng.shuffle(out)
    return out


def lora_state(model) -> dict:
    return {n: p.detach().cpu() for n, p in model.named_parameters() if p.requires_grad}


def train(
    model,
    engine,
    option_ids,
    events: list[dict],
    args: argparse.Namespace,
    *,
    fp16: bool = False,
    completed_epochs: int = 0,
) -> dict:
    """Train LoRA and checkpoint a fixed plan, with optional FP16 gradient scaling."""
    out = args.output_dir
    plan = [
        u
        for epoch in range(completed_epochs, completed_epochs + args.epochs)
        for u in units(events, args.set_size, args.seed + epoch)
    ]
    steps = math.ceil(len(plan) / args.accumulate)
    warmup = max(1, round(steps * 0.05))
    params = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.0)
    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer,
        lambda s: min((s + 1) / warmup, max(0.0, (steps - s) / max(1, steps - warmup))),
    )
    scaler = torch.amp.GradScaler("cuda", enabled=fp16)
    done = 0
    checkpoint = out / "checkpoint.pt"
    if checkpoint.exists():
        saved = torch.load(checkpoint, weights_only=False)
        if saved["plan_sha256"] != json_sha256(plan):
            raise ValueError("checkpoint belongs to a different training plan")
        model.load_state_dict(saved["lora"], strict=False)
        optimizer.load_state_dict(saved["optimizer"])
        scheduler.load_state_dict(saved["scheduler"])
        if fp16:
            scaler.load_state_dict(saved["scaler"])
        done = saved["units_done"]
        print(f"resuming at unit {done}/{len(plan)}", flush=True)
    model.train()
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    engine.token_budget = 1
    log = (out / "train_log.jsonl").open("a", encoding="utf-8")
    started, window = time.perf_counter(), []
    for u in range(done, len(plan)):
        index, order = plan[u]
        e = events[index]
        asked = engine_questions(engine, e)
        request = (e["state"], [asked[k] for k in order], [])
        with torch.autocast("cuda", dtype=torch.float16, enabled=fp16):
            scores = torch.stack(option_scores(engine, option_ids, [request])[0]).float()
        target = torch.tensor([LABELS.index(e["labels"][k]) for k in order], device=scores.device)
        loss = F.cross_entropy(scores, target)
        scaler.scale(loss / args.accumulate).backward()
        window.append(loss.item())
        if (u + 1) % args.accumulate == 0 or u + 1 == len(plan):
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(params, 1.0)
            scale = scaler.get_scale()
            scaler.step(optimizer)
            scaler.update()
            if not fp16 or scaler.get_scale() >= scale:
                scheduler.step()
            optimizer.zero_grad(set_to_none=True)
            step = (u + 1 + args.accumulate - 1) // args.accumulate
            if step % args.log_every == 0 or u + 1 == len(plan):
                elapsed = time.perf_counter() - started
                row = {
                    "step": step,
                    "steps": steps,
                    "unit": u + 1,
                    "loss": round(float(np.mean(window)), 5),
                    "lr": scheduler.get_last_lr()[0],
                    "seconds": round(elapsed, 1),
                    "peak_memory_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2),
                }
                log.write(json.dumps(row) + "\n")
                log.flush()
                print(json.dumps(row), flush=True)
                window = []
            if step % args.checkpoint_every == 0 or u + 1 == len(plan):
                torch.save(
                    {
                        "lora": lora_state(model),
                        "optimizer": optimizer.state_dict(),
                        "scheduler": scheduler.state_dict(),
                        "units_done": u + 1,
                        "plan_sha256": json_sha256(plan),
                        **({"scaler": scaler.state_dict()} if fp16 else {}),
                    },
                    checkpoint.with_suffix(".tmp"),
                )
                checkpoint.with_suffix(".tmp").replace(checkpoint)
    log.close()
    model.gradient_checkpointing_disable()
    torch.save(lora_state(model), out / "adapter.pt")
    return {"units": len(plan), "optimizer_steps": steps, "warmup_steps": warmup}


# ---------------------------------------------------------------- scoring


def probabilities(rows: list[dict], temperature: float) -> np.ndarray:
    s = np.array([r["scores"] for r in rows]) / temperature
    s -= s.max(1, keepdims=True)
    p = np.exp(s)
    return p / p.sum(1, keepdims=True)


def fit_temperature(rows: list[dict]) -> float:
    gold = np.array([LABELS.index(r["label"]) for r in rows])
    grid = np.exp(np.linspace(math.log(0.05), math.log(20), 400))
    nll = [-np.log(probabilities(rows, t)[np.arange(len(gold)), gold] + 1e-12).mean() for t in grid]
    return float(grid[int(np.argmin(nll))])


def metrics(gold: list[str], probs: np.ndarray) -> dict:
    y = np.array([LABELS.index(g) for g in gold])
    pred = probs.argmax(1)
    onehot = np.eye(len(LABELS))[y]
    conf = probs.max(1)
    bins = np.minimum((conf * 10).astype(int), 9)
    ece = sum(
        abs((pred[bins == b] == y[bins == b]).mean() - conf[bins == b].mean()) * (bins == b).mean()
        for b in range(10)
        if (bins == b).any()
    )
    return {
        "pairs": int(len(y)),
        "macro_f1": round(float(f1_score(y, pred, labels=[0, 1, 2], average="macro")), 4),
        "per_label_f1": dict(
            zip(
                LABELS,
                (round(float(x), 4) for x in f1_score(y, pred, labels=[0, 1, 2], average=None)),
                strict=True,
            )
        ),
        "brier": round(float(((probs - onehot) ** 2).sum(1).mean()), 4),
        "ece_10": round(float(ece), 4),
        "confusion": [[int(((y == i) & (pred == j)).sum()) for j in range(3)] for i in range(3)],
    }


def segments(rows: list[dict], probs: np.ndarray, dependent: set) -> dict:
    keys = {
        "all": lambda r: True,
        "email": lambda r: r["source_type"] == "email",
        "web": lambda r: r["source_type"] == "web",
        "profile_dependent": lambda r: (r["doc_id"], r["event_id"]) in dependent,
    }
    out = {}
    for name, keep in keys.items():
        idx = [i for i, r in enumerate(rows) if keep(r)]
        if idx:
            out[name] = metrics([rows[i]["label"] for i in idx], probs[idx])
    return out


def lightgbm_rows(args: argparse.Namespace, keys: list[tuple]) -> dict | None:
    path = args.lightgbm_run / "oof_predictions.jsonl"
    if not path.exists():
        return None
    wanted = set(keys)
    found = {}
    for r in read_jsonl(path):
        k = (r["doc_id"], r["event_id"], r["profile_id"])
        if r["seed"] == args.seed and r["fold"] == args.fold and k in wanted:
            found[k] = [r["probabilities"][label] for label in LABELS]
    if len(found) != len(wanted):
        raise ValueError(f"LightGBM run has {len(found)} of {len(wanted)} held-out pairs")
    return found


# ---------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("human", "none"), required=True)
    parser.add_argument("--split-dir", type=Path, default=DEFAULT_SPLIT)
    parser.add_argument("--sample-dir", type=Path, default=DEFAULT_SAMPLE)
    parser.add_argument("--lightgbm-run", type=Path)
    parser.add_argument("--fold", type=int, default=0)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--dev-share", type=float, default=0.1)
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--set-size", type=int, default=16)
    parser.add_argument("--accumulate", type=int, default=4)
    parser.add_argument("--log-every", type=int, default=25)
    parser.add_argument("--checkpoint-every", type=int, default=100)
    parser.add_argument("--score-budget", type=int, default=2048)
    parser.add_argument(
        "--memory-fraction",
        type=float,
        default=0.88,
        help="cap on PyTorch's share of GPU memory, so it frees its cache instead of "
        "spilling into shared system memory",
    )
    parser.add_argument("--limit-events", type=int, help="software check on a few events")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--no-flash", action=argparse.BooleanOptionalAction, default=platform.system() == "Windows"
    )
    args = parser.parse_args()
    lgbm_mode = "human" if args.mode == "human" else "none"
    args.lightgbm_run = args.lightgbm_run or DEFAULT_RUNS / f"2026-11-26-lightgbm-{lgbm_mode}-ref50"
    args.folds = args.lightgbm_run / "folds.jsonl"
    suffix = "-check" if args.limit_events else ""
    args.output_dir = args.output_dir or Path(
        f"reports/generated/d1-finetune/fold{args.fold}-{args.mode}{suffix}"
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(args.seed)
    torch.cuda.set_per_process_memory_fraction(args.memory_fraction)

    events, provenance = load_events(args)
    parts = assign(events, args)
    dependent = {(e["doc_id"], e["event_id"]) for e in events if len(set(e["labels"])) > 1}
    counts = {
        k: {
            "events": len(v),
            "pairs": sum(len(e["labels"]) for e in v),
            "labels": dict(Counter(label for e in v for label in e["labels"])),
        }
        for k, v in parts.items()
    }
    print(json.dumps(counts), flush=True)
    record_path = args.output_dir / "record.json"
    record = {
        "created_at": datetime.now(UTC).isoformat(),
        "model": MODEL_ID,
        "revision": REVISION,
        "label_origin": "constraint_rule",
        "mode": args.mode,
        "fold": args.fold,
        "seed": args.seed,
        "folds_path": args.folds.as_posix(),
        "folds_sha256": file_sha256(args.folds),
        "args": {k: (v.as_posix() if isinstance(v, Path) else v) for k, v in vars(args).items()},
        "counts": counts,
        **provenance,
        **git_state(),
        "script_sha256": file_sha256(Path(__file__)),
        "uv_lock_sha256": file_sha256(Path("uv.lock")),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "torch": torch.__version__,
        "gpu": torch.cuda.get_device_name(0),
    }
    write_json(record_path, record)

    model, engine, option_ids, leaves = load_model(args)
    record["lora_targets"] = leaves
    record["trainable_parameters"] = sum(p.numel() for p in model.parameters() if p.requires_grad)
    timings = {}
    for split in ("dev", "test"):
        path = args.output_dir / f"base_{split}.jsonl"
        if not path.exists():
            t0 = time.perf_counter()
            score_events(engine, option_ids, parts[split], path, args.score_budget)
            timings[f"base_{split}_seconds"] = round(time.perf_counter() - t0, 1)
    if not (args.output_dir / "adapter.pt").exists():
        t0 = time.perf_counter()
        record["training"] = train(model, engine, option_ids, parts["train"], args)
        timings["train_seconds"] = round(time.perf_counter() - t0, 1)
    else:
        model.load_state_dict(torch.load(args.output_dir / "adapter.pt"), strict=False)
    for split in ("dev", "test"):
        path = args.output_dir / f"trained_{split}.jsonl"
        if not path.exists():
            t0 = time.perf_counter()
            score_events(engine, option_ids, parts[split], path, args.score_budget)
            timings[f"trained_{split}_seconds"] = round(time.perf_counter() - t0, 1)
    record["timings"] = timings
    record["peak_memory_gib"] = round(torch.cuda.max_memory_allocated() / 2**30, 2)

    results = {}
    for phase in ("base", "trained"):
        dev = read_jsonl(args.output_dir / f"{phase}_dev.jsonl")
        test = read_jsonl(args.output_dir / f"{phase}_test.jsonl")
        fitted = fit_temperature(dev)
        temps = {"dev_fitted": fitted}
        if phase == "base":
            temps["served"] = SERVED_TEMPERATURE
        results[phase] = {
            name: {"temperature": t, "test": segments(test, probabilities(test, t), dependent)}
            for name, t in temps.items()
        }
    test = read_jsonl(args.output_dir / "trained_test.jsonl")
    keys = [(r["doc_id"], r["event_id"], r["profile_id"]) for r in test]
    lgbm = lightgbm_rows(args, keys)
    if lgbm is not None and not args.limit_events:
        probs = np.array([lgbm[k] for k in keys])
        results["lightgbm_oof_same_pairs"] = {
            "run": args.lightgbm_run.as_posix(),
            "test": segments(test, probs, dependent),
        }
    record["results"] = results
    write_json(record_path, record)
    write_json(args.output_dir / "metrics.json", results)
    blocks = {
        f"{phase}/{name}": block
        for phase in ("base", "trained")
        for name, block in results[phase].items()
    }
    if "lightgbm_oof_same_pairs" in results:
        blocks["lightgbm/oof"] = results["lightgbm_oof_same_pairs"]
    summary = {
        key: {seg: v["macro_f1"] for seg, v in block["test"].items()}
        for key, block in blocks.items()
    }
    print(json.dumps(summary, indent=1), flush=True)


if __name__ == "__main__":
    main()
