"""Fine-tune ViT5 on frozen train windows and keep the checkpoint with the best validation links.

Only train and validation are read. Every epoch logs the cross-entropy per target token
on train and validation; evaluation epochs also generate validation and score the
role-labeled link micro-F1 (the report's main metric), then span micro-F1, with
``vit5_examples.exact_scores``. The best of these selects the checkpoint, and training
stops ``patience`` epochs after the best one. Reported results come from the shared
scorer. The run directory receives ``run.json`` (provenance hashes checked by the
scorer), ``train_log.jsonl``, ``validation-predictions.json`` and the best checkpoint.

    uv run --extra vit5 python tools/vit5_train.py --split data/processed/<release> \
        --config <config.json> --output reports/generated/vit5/runs/<name>

``--limit-train`` and ``--limit-validation`` take the first documents of each part for
smoke tests; such runs are not comparable with full runs.
"""

import argparse
import hashlib
import json
import math
import os
import platform
import random
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from importlib.metadata import version
from pathlib import Path

import torch
from smartnotice.modeling.vit5_data import development_hashes, load_part
from smartnotice.modeling.vit5_examples import (
    build_examples,
    exact_scores,
    resolve_outputs,
)
from smartnotice.modeling.vit5_format import scorer_row
from smartnotice.modeling.vit5_model import (
    MODEL,
    REVISION,
    FormatConfig,
    autocast,
    encode_sources,
    encode_targets,
    generate,
    load_model,
    load_tokenizer,
    token_loss,
)
from smartnotice.preprocessing.split import DEFAULT_SEED
from transformers import get_linear_schedule_with_warmup
from transformers.optimization import Adafactor


@dataclass
class TrainConfig:
    """Hyperparameters of one run; ``config.json`` overrides any default."""

    model: str = MODEL
    revision: str = REVISION
    max_source: int = 1024
    max_target: int = 1024
    overlap_sentences: int = 1
    optimizer: str = "adamw"
    lr: float = 3e-4
    weight_decay: float = 0.01
    warmup_ratio: float = 0.05
    epochs: int = 20
    # Epochs without a better validation score before training stops.
    patience: int = 5
    eval_every: int = 1
    first_eval: int = 1
    batch: int = 4
    grad_accum: int = 4
    eval_batch: int = 8
    max_grad_norm: float = 1.0
    precision: str = "fp32"
    gradient_checkpointing: bool = True
    seed: int = DEFAULT_SEED
    train_sources: list[str] = field(default_factory=lambda: ["email", "web"])
    max_new_tokens: int = 1024
    num_beams: int = 1
    max_hours: float | None = None


def git_commit() -> str | None:
    """Return the code commit from ``SMARTNOTICE_COMMIT`` or the local Git checkout."""
    if os.environ.get("SMARTNOTICE_COMMIT"):
        return os.environ["SMARTNOTICE_COMMIT"]
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip()


def uncommitted_code() -> dict | None:
    """Describe uncommitted changes to ``src`` and ``tools``; None outside a Git checkout.

    Returns ``{"dirty": bool, "diff_sha256": str | None}`` so a run made from a modified
    tree is not mistaken for its recorded commit. Kaggle runs rely on ``bundle.json``.
    """
    try:
        diff = subprocess.run(
            ["git", "diff", "HEAD", "--", "src", "tools"],
            capture_output=True,
            check=True,
        ).stdout
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "--", "src", "tools"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        return None
    dirty = bool(diff or untracked)
    digest = hashlib.sha256(diff + "\n".join(untracked).encode("utf-8")).hexdigest()
    return {"dirty": dirty, "diff_sha256": digest if dirty else None, "untracked": untracked}


def file_digest(path: Path) -> str | None:
    """Return the SHA-256 of a file, or None when it is absent."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def environment(device: torch.device) -> dict:
    """Describe software and hardware for the run record."""
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "torch": torch.__version__,
        "transformers": version("transformers"),
        "sentencepiece": version("sentencepiece"),
        "cuda": torch.version.cuda,
        "device": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
        "uv_lock_sha256": file_digest(Path("uv.lock")),
        "git_commit": git_commit(),
        "uncommitted_code": uncommitted_code(),
    }


def batches(examples, size: int, rng: random.Random) -> list[list]:
    """Shuffle, then group examples of similar source length to limit padding."""
    indices = list(range(len(examples)))
    rng.shuffle(indices)
    chunk = size * 32
    groups = []
    for begin in range(0, len(indices), chunk):
        part = sorted(indices[begin : begin + chunk], key=lambda i: len(examples[i].source))
        groups += [part[i : i + size] for i in range(0, len(part), size)]
    rng.shuffle(groups)
    return [[examples[i] for i in group] for group in groups]


def make_optimizer(model, config: TrainConfig):
    """Return AdamW or Adafactor with a fixed learning rate schedule input."""
    if config.optimizer == "adamw":
        return torch.optim.AdamW(model.parameters(), lr=config.lr, weight_decay=config.weight_decay)
    if config.optimizer == "adafactor":
        return Adafactor(
            model.parameters(),
            lr=config.lr,
            relative_step=False,
            scale_parameter=False,
            warmup_init=False,
        )
    raise ValueError(f"Unknown optimizer: {config.optimizer}")


def evaluate(model, tokenizer, documents, examples, config, device) -> tuple[dict, list, dict]:
    """Generate validation windows and return scores, scorer rows, and parse counts."""
    outputs, timing = generate(
        model,
        tokenizer,
        examples,
        max_source=config.max_source,
        max_new_tokens=config.max_new_tokens,
        batch_size=config.eval_batch,
        device=device,
        precision=config.precision,
        num_beams=config.num_beams,
    )
    predictions, stats = resolve_outputs(documents, examples, outputs)
    scores = exact_scores(documents, predictions)
    rows = [scorer_row(doc_id, prediction) for doc_id, prediction in predictions.items()]
    return scores | {"parse": stats.as_dict(), "generation": timing}, rows, outputs


def main() -> None:
    """Train, select on validation, and write the run record."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit-train", type=int)
    parser.add_argument("--limit-validation", type=int)
    parser.add_argument("--save-checkpoint", action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()

    overrides = json.loads(args.config.read_text(encoding="utf-8")) if args.config else {}
    config = TrainConfig(**overrides)
    if args.output.exists() and any(args.output.iterdir()):
        raise SystemExit(f"Refusing to overwrite a non-empty run directory: {args.output}")
    args.output.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    rng = random.Random(config.seed)
    torch.manual_seed(config.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    hashes = development_hashes(args.split)
    train_docs = [
        d for d in load_part(args.split, "train") if d.notice.source_type in config.train_sources
    ]
    validation_docs = load_part(args.split, "validation")
    if args.limit_train:
        train_docs = train_docs[: args.limit_train]
    if args.limit_validation:
        validation_docs = validation_docs[: args.limit_validation]

    tokenizer = load_tokenizer(config.model, config.revision)
    train_examples, train_stats = build_examples(
        train_docs, tokenizer, config.max_source, config.overlap_sentences
    )
    validation_examples, validation_stats = build_examples(
        validation_docs, tokenizer, config.max_source, config.overlap_sentences
    )
    target_lengths = [len(tokenizer(example.target)["input_ids"]) for example in train_examples]
    truncated_targets = sum(length > config.max_target for length in target_lengths)

    model = load_model(config.model, device, tokenizer, config.revision)
    if config.gradient_checkpointing:
        model.gradient_checkpointing_enable()
        model.config.use_cache = False
    optimizer = make_optimizer(model, config)
    total_steps = config.epochs * math.ceil(
        math.ceil(len(train_examples) / config.batch) / config.grad_accum
    )
    scheduler = get_linear_schedule_with_warmup(
        optimizer, int(config.warmup_ratio * total_steps), total_steps
    )
    scaler = torch.amp.GradScaler(enabled=config.precision == "fp16")
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)

    record = {
        "task": "vit5-structured-generation",
        "provenance": {"split": str(args.split), "hashes": hashes},
        "config": asdict(config),
        "smoke_limits": {"train": args.limit_train, "validation": args.limit_validation},
        "environment": environment(device),
        "parameters": {
            "total": sum(p.numel() for p in model.parameters()),
            "trainable": sum(p.numel() for p in model.parameters() if p.requires_grad),
            "vocabulary": len(tokenizer),
        },
        "data": {
            "train_documents": len(train_docs),
            "validation_documents": len(validation_docs),
            "train": asdict(train_stats),
            "validation": asdict(validation_stats),
            "train_targets_over_max_target": truncated_targets,
            "train_target_tokens_max": max(target_lengths, default=0),
            "train_sources_over_max_source": sum(
                len(tokenizer(e.source)["input_ids"]) > config.max_source for e in train_examples
            ),
        },
        "history": [],
    }
    log = (args.output / "train_log.jsonl").open("w", encoding="utf-8")
    best, best_key, step = None, None, 0
    train_seconds = 0.0
    for epoch in range(1, config.epochs + 1):
        model.train()
        epoch_started = time.perf_counter()
        loss_sum, loss_tokens = 0.0, 0
        batch_count = math.ceil(len(train_examples) / config.batch)
        for index, batch in enumerate(batches(train_examples, config.batch, rng), 1):
            inputs = encode_sources(tokenizer, batch, config.max_source).to(device)
            labels = encode_targets(tokenizer, batch, config.max_target).to(device)
            with autocast(device, config.precision):
                loss = model(**inputs, labels=labels).loss
            if not torch.isfinite(loss):
                raise SystemExit(f"Non-finite loss at epoch {epoch}, batch {index}")
            count = int((labels != -100).sum())
            loss_sum += loss.item() * count
            loss_tokens += count
            scaler.scale(loss / config.grad_accum).backward()
            if index % config.grad_accum == 0 or index == batch_count:
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), config.max_grad_norm)
                scaler.step(optimizer)
                scaler.update()
                optimizer.zero_grad(set_to_none=True)
                scheduler.step()
                step += 1
        seconds = time.perf_counter() - epoch_started
        train_seconds += seconds
        entry = {
            "epoch": epoch,
            "optimizer_steps": step,
            # Training loss averages over the epoch while weights change (dropout on).
            "train_loss": loss_sum / loss_tokens,
            "validation_loss": token_loss(
                model,
                tokenizer,
                validation_examples,
                max_source=config.max_source,
                max_target=config.max_target,
                batch_size=config.eval_batch,
                device=device,
                precision=config.precision,
            ),
            "train_seconds": seconds,
        }
        due = epoch >= config.first_eval and (epoch - config.first_eval) % config.eval_every == 0
        # A time budget (e.g. a Kaggle session) ends training after this epoch with a final
        # validation, so the run still writes its record and best checkpoint.
        out_of_time = (
            config.max_hours is not None and time.perf_counter() - started > config.max_hours * 3600
        )
        if due or epoch == config.epochs or out_of_time:
            scores, rows, _ = evaluate(
                model, tokenizer, validation_docs, validation_examples, config, device
            )
            entry["validation"] = scores
            key = (scores["link"]["f1"], scores["span"]["f1"])
            if best_key is None or key > best_key:
                best_key, best = key, epoch
                write_json(args.output / "validation-predictions.json", rows)
                write_json(args.output / "validation-parse_stats.json", scores["parse"])
                if args.save_checkpoint:
                    checkpoint = args.output / "checkpoint"
                    model.save_pretrained(checkpoint)
                    tokenizer.save_pretrained(checkpoint)
                    FormatConfig(
                        config.model,
                        config.revision,
                        max_source=config.max_source,
                        max_target=config.max_target,
                        overlap_sentences=config.overlap_sentences,
                    ).save(checkpoint)
        if device.type == "cuda":
            entry["peak_memory_mib"] = torch.cuda.max_memory_allocated(device) / 2**20
        record["history"].append(entry)
        log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        log.flush()
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        if best is not None and epoch - best >= config.patience:
            record["stopped_early_after_epoch"] = epoch
            break
        if out_of_time:
            record["stopped_for_time_after_epoch"] = epoch
            break
    log.close()
    record["selection"] = {
        "criterion": "validation link micro-F1, then span micro-F1",
        "best_epoch": best,
        "best_link_f1": best_key[0] if best_key else None,
        "best_span_f1": best_key[1] if best_key else None,
    }
    record["timing"] = {
        "train_seconds": train_seconds,
        "train_minutes": train_seconds / 60,
        "total_seconds": time.perf_counter() - started,
        "seconds_per_optimizer_step": train_seconds / step if step else None,
    }
    write_json(args.output / "run.json", record)


def write_json(path: Path, value) -> None:
    """Write UTF-8 JSON with a trailing newline."""
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
