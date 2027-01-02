"""Train a small classifier on frozen d1-2B features, on every LightGBM fold.

d1-2B is never updated. One pass over the reference sample stores the hidden
state at each pair's answer slot for a few layers, plus the untrained model's
own option scores. The features do not depend on the fold, so that single pass
serves all five folds. Each fold then uses the same train, dev, and test events
as ``d1_finetune.py`` (dev is used for head selection, early stopping, and the
softmax temperature; test events are scored once, by the selected head).

Labels are rule-derived silver labels (``constraint_rule``). LightGBM trained on
every non-test event, including the dev events, so it saw slightly more data.

    uv run --extra ml --extra decision-train python tools/d1_frozen_head.py --mode human

Outputs hold IDs, labels, scores, and numeric features, never notice text.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from random import Random

import d1_finetune as ft
import numpy as np
import torch
import torch.nn.functional as F
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.llm import json_sha256
from smartnotice.modeling.decision_reference import LABELS
from smartnotice.preprocessing.split import DEFAULT_SEED

FOLDS = range(5)
SHARD_EVENTS = 64
HEADS = [(kind, wd) for kind in ("linear", "mlp") for wd in (0.01, 0.1, 1.0)]
SEGMENTS = ("all", "email", "web", "profile_dependent")


# ---------------------------------------------------------------- features


def load_backbone(args: argparse.Namespace):
    from transformers import AutoModel

    model = AutoModel.from_pretrained(
        ft.MODEL_ID, revision=ft.REVISION, trust_remote_code=True, dtype=torch.bfloat16
    ).to("cuda")
    if args.no_flash:
        ft.remote_module(model, "attention")._fused = lambda q: False
    for p in model.parameters():
        p.requires_grad = False
    engine = model.engine
    engine.set_size = args.set_size
    engine.token_budget = args.score_budget
    blocks = next(
        m
        for n, m in model.named_modules()
        if isinstance(m, torch.nn.ModuleList)
        and n.endswith("layers")
        and "language_model" in n
        and len(m) == model.config.text_config.num_hidden_layers
    )
    return model, engine, blocks


class SlotFeatures:
    """Hidden states at the answer slots of the latest forward pass.

    The last layer is read as the LM head receives it, so it is already the
    slots. Earlier layers are captured whole and indexed by the caller.
    """

    def __init__(self, model, blocks, layers: list[int]) -> None:
        self.hidden: dict[int, torch.Tensor] = {}
        self.last_layer = len(blocks)
        model.get_output_embeddings().register_forward_pre_hook(self._head)
        for n in layers:
            if n != self.last_layer:
                blocks[n - 1].register_forward_hook(self._block(n))

    def _head(self, module, inputs) -> None:
        self.hidden[self.last_layer] = inputs[0]

    def _block(self, n: int):
        def hook(module, inputs, output) -> None:
            self.hidden[n] = output[0] if isinstance(output, tuple) else output

        return hook


def extract_event_features(engine, tap, layers, events: list[dict], option_ids) -> tuple:
    """Features per layer, option scores, and pair keys for `events`, in event order."""
    requests = [(e["state"], ft.engine_questions(engine, e), []) for e in events]
    seqs = engine._sequences(requests, set_size=engine.set_size)
    base = {(i, k): None for i, (_, qs, _) in enumerate(requests) for k in range(len(qs))}
    features = {n: dict.fromkeys(base) for n in layers}
    scores = dict.fromkeys(base)
    for batch in engine._batches(seqs):
        slots = []
        for row, b in enumerate(batch):
            i, first = seqs[b][:2]
            for k, ends in enumerate(seqs[b][5]):
                slots.append((row, (i, first + k), requests[i][1][first + k], ends[0]))
        logz, _ = engine._slot_logits(seqs, batch, slots, None)
        rows = torch.tensor([s[0] for s in slots], device=logz.device)
        ends = torch.tensor([s[3] for s in slots], device=logz.device)
        for n in layers:
            hidden = tap.hidden[n]
            at_slots = hidden if n == tap.last_layer else hidden[rows, ends]
            for (_, key, _, _), v in zip(slots, at_slots.float().cpu().numpy(), strict=True):
                features[n][key] = v
        for j, (_, key, q, _) in enumerate(slots):
            scores[key] = torch.stack([logz[j, g].max() for g in option_ids(q)]).tolist()
    keys = list(base)
    return (
        {n: np.stack([features[n][k] for k in keys]) for n in layers},
        np.array([scores[k] for k in keys], dtype=np.float32),
    )


def extract(args: argparse.Namespace, events: list[dict], layers: list[int]) -> dict:
    """Store shards under ``features/``; existing shards of the same plan are kept."""
    folder = args.output_dir / "features"
    folder.mkdir(exist_ok=True)
    plan = {
        "model": ft.MODEL_ID,
        "revision": ft.REVISION,
        "mode": args.mode,
        "layers": layers,
        "set_size": args.set_size,
        "score_budget": args.score_budget,
        "pairs_sha256": json_sha256(
            [[e["doc_id"], e["event_id"], e["profile_ids"], e["labels"]] for e in events]
        ),
        "sample_sha256": args.provenance["sample_sha256"],
        "script_sha256": ft.file_sha256(Path(__file__)),
    }
    plan_path = folder / "plan.json"
    # The script hash is recorded, not compared: an edit to the head code must
    # not discard the extracted features.
    if plan_path.exists():
        saved = json.loads(plan_path.read_text(encoding="utf-8"))
        ignore = {"script_sha256"}
        if {k: v for k, v in saved.items() if k not in ignore} != {
            k: v for k, v in plan.items() if k not in ignore
        }:
            raise ValueError(f"{folder} holds features from a different plan")
        plan = saved
    else:
        ft.write_json(plan_path, plan)
    starts = list(range(0, len(events), SHARD_EVENTS))
    todo = [s for s in starts if not (folder / f"shard_{s:05d}.npz").exists()]
    timings = {"shards": len(starts), "computed": len(todo)}
    if todo:
        model, engine, blocks = load_backbone(args)
        tap = SlotFeatures(model, blocks, layers)
        groups: dict = {}

        def option_ids(q):
            key = tuple(q.criteria)
            if key not in groups:
                groups[key] = ft.remote_module(model, "prompt").readout_ids(engine.tokenizer, q)
            return groups[key]

        t0 = time.perf_counter()
        with torch.inference_mode():
            for s in todo:
                parts, shard_events = [], events[s : s + SHARD_EVENTS]
                for c in range(0, len(shard_events), 8):
                    parts.append(
                        extract_event_features(
                            engine, tap, layers, shard_events[c : c + 8], option_ids
                        )
                    )
                arrays = {
                    f"layer{n}": np.concatenate([p[0][n] for p in parts]).astype(np.float16)
                    for n in layers
                }
                if any(not np.isfinite(a).all() for a in arrays.values()):
                    raise ValueError("non-finite features after the float16 conversion")
                arrays["scores"] = np.concatenate([p[1] for p in parts])
                tmp = folder / f"shard_{s:05d}.tmp.npz"
                np.savez(tmp, **arrays)
                tmp.replace(folder / f"shard_{s:05d}.npz")
                elapsed = time.perf_counter() - t0
                done = todo.index(s) + 1
                print(
                    json.dumps(
                        {
                            "shard": done,
                            "shards": len(todo),
                            "seconds": round(elapsed, 1),
                            "eta_seconds": round(elapsed / done * (len(todo) - done), 1),
                        }
                    ),
                    flush=True,
                )
        timings["extract_seconds"] = round(time.perf_counter() - t0, 1)
        timings["extract_peak_memory_gib"] = round(torch.cuda.max_memory_allocated() / 2**30, 2)
        del model, engine, tap
        torch.cuda.empty_cache()
    return timings


def load_features(args, events: list[dict], layers: list[int]):
    folder = args.output_dir / "features"
    shards = [np.load(folder / f"shard_{s:05d}.npz") for s in range(0, len(events), SHARD_EVENTS)]
    x = {n: np.concatenate([s[f"layer{n}"] for s in shards]) for n in layers}
    scores = np.concatenate([s["scores"] for s in shards])
    if len(scores) != sum(len(e["labels"]) for e in events):
        raise ValueError("feature rows do not match the event pairs")
    return x, scores


# ---------------------------------------------------------------- head


def build_head(kind: str, width: int, seed: int) -> torch.nn.Module:
    torch.manual_seed(seed)
    if kind == "linear":
        return torch.nn.Linear(width, 3)
    return torch.nn.Sequential(
        torch.nn.Linear(width, 256),
        torch.nn.GELU(),
        torch.nn.Dropout(0.1),
        torch.nn.Linear(256, 3),
    )


def train_head(kind, wd, x, y, xd, yd, args) -> tuple[float, int, dict]:
    """Best dev log loss over epochs, its epoch (1-based), and that head's state."""
    head = build_head(kind, x.shape[1], args.seed).cuda()
    opt = torch.optim.AdamW(head.parameters(), lr=args.head_lr, weight_decay=wd)
    gen = torch.Generator(device="cuda").manual_seed(args.seed)
    best = (float("inf"), 0, None)
    for epoch in range(1, args.head_epochs + 1):
        head.train()
        for b in torch.randperm(len(x), device="cuda", generator=gen).split(512):
            loss = F.cross_entropy(head(x[b]), y[b])
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        head.eval()
        with torch.inference_mode():
            nll = float(F.cross_entropy(head(xd), yd))
        if nll < best[0]:
            state = {k: v.detach().clone() for k, v in head.state_dict().items()}
            best = (nll, epoch, state)
    return best


def rows_for(events, index, scores) -> list[dict]:
    """Prediction rows in the format of ``d1_finetune.py``."""
    out, offset = [], 0
    for e in events:
        for pid, label in zip(e["profile_ids"], e["labels"], strict=True):
            out.append(
                {
                    "doc_id": e["doc_id"],
                    "event_id": e["event_id"],
                    "profile_id": pid,
                    "group_id": e["group_id"],
                    "source_type": e["source_type"],
                    "label": label,
                    "scores": [round(float(v), 6) for v in scores[index[offset]]],
                }
            )
            offset += 1
    return out


def run_fold(fold, events, offsets, x_all, base_scores, args):
    """Select a head on the fold's dev events, then score dev and test once."""
    ns = argparse.Namespace(**{**vars(args), "fold": fold, "limit_events": None})
    parts = ft.assign(events, ns)
    index = {
        k: np.concatenate([np.arange(*offsets[(e["doc_id"], e["event_id"])]) for e in v])
        for k, v in parts.items()
        if v
    }
    label_of = {
        k: np.array([LABELS.index(lab) for e in v for lab in e["labels"]]) for k, v in parts.items()
    }
    trials = []
    best = None
    for layer, x16 in x_all.items():
        train = x16[index["train"]].astype(np.float32)
        mean, std = train.mean(0), train.std(0) + 1e-6
        tensors = {
            k: torch.tensor((x16[index[k]].astype(np.float32) - mean) / std, device="cuda")
            for k in ("train", "dev")
        }
        y = torch.tensor(label_of["train"], device="cuda")
        yd = torch.tensor(label_of["dev"], device="cuda")
        for kind, wd in HEADS:
            nll, epoch, state = train_head(kind, wd, tensors["train"], y, tensors["dev"], yd, args)
            trials.append(
                {"layer": layer, "head": kind, "weight_decay": wd, "dev_nll": nll, "epoch": epoch}
            )
            if best is None or nll < best["dev_nll"]:
                best = {**trials[-1], "state": state, "mean": mean, "std": std}
        del tensors
    chosen = {k: v for k, v in best.items() if k not in {"state", "mean", "std"}}
    head = build_head(best["head"], len(best["mean"]), args.seed).cuda()
    head.load_state_dict(best["state"])
    head.eval()
    x16 = x_all[best["layer"]]
    rows = {}
    for split in ("dev", "test"):
        z = (x16[index[split]].astype(np.float32) - best["mean"]) / best["std"]
        with torch.inference_mode():
            logits = head(torch.tensor(z, device="cuda")).float().cpu().numpy()
        rows[split] = rows_for(parts[split], np.arange(len(logits)), logits)
        rows[f"base_{split}"] = rows_for(parts[split], index[split], base_scores)
    temps = {
        name: ft.fit_temperature(rows["dev" if name == "head" else "base_dev"])
        for name in ("head", "base")
    }
    counts = {
        k: {"events": len(v), "pairs": sum(len(e["labels"]) for e in v)} for k, v in parts.items()
    }
    return {
        "chosen": chosen,
        "trials": trials,
        "temperatures": temps,
        "counts": counts,
        "test_rows": rows["test"],
        "base_rows": rows["base_test"],
    }


# ---------------------------------------------------------------- comparison


def key_of(r: dict) -> tuple:
    return (r["doc_id"], r["event_id"], r["profile_id"])


def members(rows: list[dict], dependent: set) -> dict[str, np.ndarray]:
    return {
        "all": np.ones(len(rows), dtype=bool),
        "email": np.array([r["source_type"] == "email" for r in rows]),
        "web": np.array([r["source_type"] == "web" for r in rows]),
        "profile_dependent": np.array([(r["doc_id"], r["event_id"]) in dependent for r in rows]),
    }


def macro_f1(c: np.ndarray) -> float:
    tp, den = np.diag(c), c.sum(0) + c.sum(1)
    return float(np.divide(2 * tp, den, out=np.zeros(3), where=den > 0).mean())


def bootstrap_difference(y, a, b, groups, keep, seed, resamples=2000) -> dict:
    """Macro-F1 of `a` minus `b` with a 95% range, resampling whole groups."""
    ids = np.array(groups)[keep]
    y, a, b = y[keep], a[keep], b[keep]
    names, inverse = np.unique(ids, return_inverse=True)

    def tables(pred):
        t = np.zeros((len(names), 3, 3))
        np.add.at(t, (inverse, y, pred), 1)
        return t

    ta, tb = tables(a), tables(b)
    rng = np.random.default_rng(seed)
    deltas = []
    for _ in range(resamples):
        pick = rng.integers(0, len(names), len(names))
        deltas.append(macro_f1(ta[pick].sum(0)) - macro_f1(tb[pick].sum(0)))
    low, high = np.percentile(deltas, [2.5, 97.5])
    return {
        "groups": len(names),
        "difference": round(macro_f1(ta.sum(0)) - macro_f1(tb.sum(0)), 4),
        "low": round(float(low), 4),
        "high": round(float(high), 4),
    }


def compare(rows, systems: dict[str, np.ndarray], pairs, dependent, seed) -> dict:
    """Bootstrap differences between systems' predictions on the same rows."""
    y = np.array([LABELS.index(r["label"]) for r in rows])
    groups = [r["group_id"] for r in rows]
    keep = members(rows, dependent)
    return {
        f"{a} minus {b}": {
            s: bootstrap_difference(
                y, systems[a].argmax(1), systems[b].argmax(1), groups, keep[s], seed
            )
            for s in SEGMENTS
            if keep[s].any()
        }
        for a, b in pairs
    }


# ---------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("human", "none"), required=True)
    parser.add_argument("--layers", type=int, nargs="+", default=[12, 18, 24])
    parser.add_argument("--split-dir", type=Path, default=ft.DEFAULT_SPLIT)
    parser.add_argument("--sample-dir", type=Path, default=ft.DEFAULT_SAMPLE)
    parser.add_argument("--lightgbm-run", type=Path)
    parser.add_argument("--lora-run", type=Path, help="fold-0 LoRA run to compare with")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--dev-share", type=float, default=0.1)
    parser.add_argument("--set-size", type=int, default=16)
    parser.add_argument("--score-budget", type=int, default=2048)
    parser.add_argument("--memory-fraction", type=float, default=0.88)
    parser.add_argument("--head-lr", type=float, default=1e-3)
    parser.add_argument("--head-epochs", type=int, default=20)
    parser.add_argument("--limit-events", type=int, help="software check: events per fold")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--no-flash", action=argparse.BooleanOptionalAction, default=platform.system() == "Windows"
    )
    args = parser.parse_args()
    args.lightgbm_run = (
        args.lightgbm_run or ft.DEFAULT_RUNS / f"2026-11-26-lightgbm-{args.mode}-ref50"
    )
    args.folds = args.lightgbm_run / "folds.jsonl"
    args.lora_run = args.lora_run or Path(f"reports/generated/d1-finetune/fold0-{args.mode}")
    suffix = "-check" if args.limit_events else ""
    args.output_dir = args.output_dir or Path(
        f"reports/generated/d1-finetune/frozen-head-{args.mode}{suffix}"
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    torch.cuda.set_per_process_memory_fraction(args.memory_fraction)

    events, provenance = ft.load_events(args)
    args.provenance = provenance
    if args.limit_events:
        fold_of = {
            r["group_id"]: r["fold"] for r in read_jsonl(args.folds) if r["seed"] == args.seed
        }
        per_fold = defaultdict(list)
        for e in events:
            per_fold[fold_of[e["group_id"]]].append(e)
        rng = Random(args.seed)
        chosen = [
            e
            for f in FOLDS
            for e in rng.sample(per_fold[f], min(len(per_fold[f]), args.limit_events))
        ]
        events = sorted(chosen, key=lambda e: (e["doc_id"], e["event_id"]))
    dependent = {(e["doc_id"], e["event_id"]) for e in events if len(set(e["labels"])) > 1}
    offsets, at = {}, 0
    for e in events:
        offsets[(e["doc_id"], e["event_id"])] = (at, at + len(e["labels"]))
        at += len(e["labels"])

    record = {
        "created_at": datetime.now(UTC).isoformat(),
        "model": ft.MODEL_ID,
        "revision": ft.REVISION,
        "label_origin": "constraint_rule",
        "mode": args.mode,
        "seed": args.seed,
        "folds_path": args.folds.as_posix(),
        "folds_sha256": ft.file_sha256(args.folds),
        "args": {
            k: (v.as_posix() if isinstance(v, Path) else v)
            for k, v in vars(args).items()
            if k != "provenance"
        },
        "counts": {
            "events": len(events),
            "pairs": at,
            "profile_dependent_events": len(dependent),
        },
        **provenance,
        **ft.git_state(),
        "script_sha256": ft.file_sha256(Path(__file__)),
        "finetune_script_sha256": ft.file_sha256(Path(ft.__file__)),
        "uv_lock_sha256": ft.file_sha256(Path("uv.lock")),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "torch": torch.__version__,
        "gpu": torch.cuda.get_device_name(0),
        "selection": "lowest dev log loss per fold over layer, head kind, weight decay, epoch",
        "head_grid": {"heads": HEADS, "layers": args.layers},
    }
    record_path = args.output_dir / "record.json"
    ft.write_json(record_path, record)

    record["timings"] = extract(args, events, args.layers)
    x_all, base_scores = load_features(args, events, args.layers)

    # How well the fused, adapter-free model reproduces the LoRA run's untrained scores.
    base_path = args.lora_run / "base_test.jsonl"
    if base_path.exists():
        earlier = {key_of(r): r["scores"] for r in read_jsonl(base_path)}
        mine = {
            (e["doc_id"], e["event_id"], pid): base_scores[
                offsets[(e["doc_id"], e["event_id"])][0] + n
            ]
            for e in events
            for n, pid in enumerate(e["profile_ids"])
        }
        shared = [k for k in earlier if k in mine]
        a = np.array([earlier[k] for k in shared])
        b = np.array([mine[k] for k in shared])
        record["base_score_check"] = {
            "pairs": len(shared),
            "max_abs_difference": round(float(np.abs(a - b).max()), 4),
            "mean_abs_difference": round(float(np.abs(a - b).mean()), 5),
            "same_top_label": round(float((a.argmax(1) == b.argmax(1)).mean()), 4),
        }

    t0 = time.perf_counter()
    folds, head_rows, base_rows = {}, [], []
    for fold in FOLDS:
        result = run_fold(fold, events, offsets, x_all, base_scores, args)
        test, base = result.pop("test_rows"), result.pop("base_rows")
        for name, rows in (("head", test), ("base", base)):
            for r in rows:
                r["fold"], r["temperature"] = fold, result["temperatures"][name]
        head_rows += test
        base_rows += base
        folds[str(fold)] = result
        print(json.dumps({"fold": fold, "chosen": result["chosen"]}), flush=True)
    record["timings"]["head_seconds"] = round(time.perf_counter() - t0, 1)
    record["folds"] = folds
    write_jsonl(args.output_dir / "head_test.jsonl", head_rows)
    write_jsonl(args.output_dir / "base_test.jsonl", base_rows)

    def tempered(rows):
        return np.concatenate([ft.probabilities([r], r["temperature"]) for r in rows])

    lgbm = None
    if not args.limit_events:
        found = {}
        for fold in FOLDS:
            ns = argparse.Namespace(**{**vars(args), "fold": fold})
            keys = [key_of(r) for r in head_rows if r["fold"] == fold]
            found.update(ft.lightgbm_rows(ns, keys))
        lgbm = np.array([found[key_of(r)] for r in head_rows])
    probs = {"head": tempered(head_rows), "base": tempered(base_rows)}
    if lgbm is not None:
        probs["lightgbm"] = lgbm
    results = {
        "pooled_five_folds": {
            name: ft.segments(head_rows, p, dependent) for name, p in probs.items()
        }
    }
    pairs = [("head", "lightgbm"), ("head", "base")] if lgbm is not None else [("head", "base")]
    results["pooled_differences"] = compare(head_rows, probs, pairs, dependent, args.seed)

    # Fold by fold, so one lucky fold does not decide the pooled result.
    fold_of_row = np.array([r["fold"] for r in head_rows])
    results["per_fold_macro_f1"] = {
        str(f): {
            name: {
                s: m["macro_f1"]
                for s, m in ft.segments(
                    [r for r, keep in zip(head_rows, fold_of_row == f, strict=True) if keep],
                    p[fold_of_row == f],
                    dependent,
                ).items()
            }
            for name, p in probs.items()
        }
        for f in FOLDS
    }

    lora_path = args.lora_run / "trained_test.jsonl"
    metrics_path = args.lora_run / "metrics.json"
    if lora_path.exists() and metrics_path.exists() and not args.limit_events:
        stored = json.loads(metrics_path.read_text(encoding="utf-8"))
        temperature = stored["trained"]["dev_fitted"]["temperature"]
        lora = {key_of(r): r for r in read_jsonl(lora_path)}
        mask = np.array([r["fold"] == 0 for r in head_rows])
        rows0 = [r for r, m in zip(head_rows, mask, strict=True) if m]
        if {key_of(r) for r in rows0} != set(lora):
            raise ValueError("LoRA run and frozen head have different fold-0 test pairs")
        ordered = [lora[key_of(r)] for r in rows0]
        fold0 = {name: p[mask] for name, p in probs.items()}
        fold0["lora"] = ft.probabilities(ordered, temperature)
        results["fold0"] = {name: ft.segments(rows0, p, dependent) for name, p in fold0.items()}
        results["fold0_differences"] = compare(
            rows0,
            fold0,
            [("lora", "head"), ("lora", "lightgbm"), ("head", "lightgbm")],
            dependent,
            args.seed,
        )
    record["results"] = results
    ft.write_json(record_path, record)
    ft.write_json(args.output_dir / "metrics.json", results)
    print(json.dumps(results["per_fold_macro_f1"], indent=1), flush=True)


if __name__ == "__main__":
    main()
