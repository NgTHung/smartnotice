"""Fit the final d1-2B LoRA adapter on every train and validation event.

The cross-validation runs in ``d1_finetune.py`` estimate how well the fixed
LoRA configuration generalizes; this script refits that same configuration
once on the whole train/validation pool, so the deployed adapter and any later
held-out scoring use one model instead of five fold models.

A seeded share of groups (``--dev-share``) is held back, as in each fold, to
fit the softmax temperature; the adapter never trains on those groups. No test
or domain_test document is read: held-out scoring is a separate step that runs
only after the abstention threshold and test labels are fixed.

GPUs without native bfloat16 (compute capability below 8.0, such as Kaggle's
T4) run the FP16 path of ``d1_finetune.train`` with gradient scaling; the
record states which precision ran.

    uv run --extra ml --extra decision-train python tools/d1_final.py --output-dir DIR

Predictions store IDs, labels, and option scores, never notice text.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from random import Random

import d1_finetune as ft
import torch


def split_pool(events: list[dict], seed: int, dev_share: float) -> dict[str, list[dict]]:
    """Hold back a seeded share of groups for temperature fitting.

    Groups are drawn exactly as ``d1_finetune.assign`` draws a fold's dev
    groups, but from the whole pool because no fold is held out.
    """
    groups = sorted({e["group_id"] for e in events})
    dev_groups = set(Random(seed).sample(groups, round(len(groups) * dev_share)))
    parts = {"train": [], "dev": []}
    for e in events:
        parts["dev" if e["group_id"] in dev_groups else "train"].append(e)
    return parts


def package_manifest(path: Path) -> dict | None:
    """The source checkout's commit and file hashes, written when the archive was built."""
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split-dir", type=Path, default=ft.DEFAULT_SPLIT)
    parser.add_argument("--sample-dir", type=Path, default=ft.DEFAULT_SAMPLE)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=Path("package.json"))
    parser.add_argument("--seed", type=int, default=ft.DEFAULT_SEED)
    parser.add_argument("--dev-share", type=float, default=0.1)
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--set-size", type=int, default=16)
    parser.add_argument("--accumulate", type=int, default=4)
    parser.add_argument("--log-every", type=int, default=25)
    parser.add_argument("--checkpoint-every", type=int, default=100)
    parser.add_argument("--score-budget", type=int, default=2048)
    parser.add_argument("--memory-fraction", type=float, default=0.88)
    parser.add_argument(
        "--fp16",
        action=argparse.BooleanOptionalAction,
        help="default: FP16 when the GPU has no native bfloat16",
    )
    parser.add_argument("--limit-events", type=int, help="software check on a few events")
    # store_true, not BooleanOptionalAction: argparse reads any "--no-" option
    # given to BooleanOptionalAction as the negation, so "--no-flash" set False.
    parser.add_argument(
        "--no-flash",
        dest="no_flash",
        action="store_true",
        help="use unfused attention; default on Windows and below compute capability 8.0",
    )
    args = parser.parse_args()
    if not 0 < args.dev_share < 1:
        parser.error("--dev-share must lie strictly between 0 and 1")
    if args.limit_events is not None and args.limit_events < 1:
        parser.error("--limit-events must be positive")
    if not torch.cuda.is_available():
        raise RuntimeError("d1_final.py needs a CUDA GPU")
    below_ampere = torch.cuda.get_device_capability(0)[0] < 8
    if args.fp16 is None:
        args.fp16 = below_ampere
    args.no_flash = args.no_flash or below_ampere or platform.system() == "Windows"
    args.mode = "human"  # the configuration compared in the report
    args.output_dir.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(args.seed)
    torch.cuda.set_per_process_memory_fraction(args.memory_fraction)

    events, provenance = ft.load_events(args)
    parts = split_pool(events, args.seed, args.dev_share)
    if args.limit_events:
        rng = Random(args.seed)
        parts = {k: rng.sample(v, min(len(v), args.limit_events)) for k, v in parts.items()}
    for name, part in parts.items():
        if not part:
            raise ValueError(f"no events in the {name} part")
    counts = {
        k: {
            "events": len(v),
            "groups": len({e["group_id"] for e in v}),
            "pairs": sum(len(e["labels"]) for e in v),
        }
        for k, v in parts.items()
    }
    print(json.dumps(counts), flush=True)

    record_path = args.output_dir / "record.json"
    record = {
        "created_at": datetime.now(UTC).isoformat(),
        "purpose": "final refit on the train/validation pool; no test documents read",
        "model": ft.MODEL_ID,
        "revision": ft.REVISION,
        "label_origin": "constraint_rule",
        "mode": args.mode,
        "seed": args.seed,
        "args": {k: (v.as_posix() if isinstance(v, Path) else v) for k, v in vars(args).items()},
        "counts": counts,
        **provenance,
        "package": package_manifest(args.manifest),
        "trainer_sha256": ft.file_sha256(Path(ft.__file__)),
        "script_sha256": ft.file_sha256(Path(__file__)),
        "uv_lock_sha256": ft.file_sha256(Path("uv.lock")),
        "precision": (
            "FP16 backbone with FP32 trainable LoRA weights and gradient scaling"
            if args.fp16
            else "bfloat16 backbone"
        ),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "transformers": version("transformers"),
        "peft": version("peft"),
        "gpu": torch.cuda.get_device_name(0),
    }
    ft.write_json(record_path, record)

    model, engine, option_ids, leaves = ft.load_model(args, fp16=args.fp16)
    record["lora_targets"] = leaves
    record["trainable_parameters"] = sum(p.numel() for p in model.parameters() if p.requires_grad)
    timings = {}
    adapter = args.output_dir / "adapter.pt"
    if not adapter.exists():
        t0 = time.perf_counter()
        record["training"] = ft.train(
            model, engine, option_ids, parts["train"], args, fp16=args.fp16
        )
        timings["train_seconds"] = round(time.perf_counter() - t0, 1)
    model.load_state_dict(torch.load(adapter, weights_only=True), strict=False)
    t0 = time.perf_counter()
    dev = ft.score_events(
        engine, option_ids, parts["dev"], args.output_dir / "trained_dev.jsonl", args.score_budget
    )
    timings["trained_dev_seconds"] = round(time.perf_counter() - t0, 1)
    temperature = ft.fit_temperature(dev)
    record["timings"] = timings
    record["peak_memory_gib"] = round(torch.cuda.max_memory_allocated() / 2**30, 2)
    record["temperature"] = temperature
    record["adapter_sha256"] = ft.file_sha256(adapter)
    # Calibration groups come from the pool, so these are in-sample checks of the
    # temperature fit, not held-out evidence.
    record["calibration_groups"] = {
        "raw": ft.metrics([r["label"] for r in dev], ft.probabilities(dev, 1.0)),
        "scaled": ft.metrics([r["label"] for r in dev], ft.probabilities(dev, temperature)),
    }
    ft.write_json(record_path, record)
    print(json.dumps({"temperature": temperature, **record["calibration_groups"]}), flush=True)


if __name__ == "__main__":
    main()
