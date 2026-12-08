"""Run fixed-configuration BamiBERT on each reference applicability fold."""

import argparse
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from platform import python_version
from tempfile import mkdtemp
from time import perf_counter

import numpy as np
import torch
from smartnotice.io import file_sha256
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.modeling.bamibert_engine import BamiEngine
from smartnotice.modeling.bamibert_ref50_data import (
    REF50_FOLDS_SHA256,
    REF50_PROFILES_SHA256,
    REF50_SAMPLE_SHA256,
    BamiRef50Data,
    load_ref50_data,
)

_CONFIG = {"encoder_layers": 1, "learning_rate": 1e-4, "epochs": 2}
_MAX_LENGTH = 128
_CHECKPOINT_FILES = (
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
)
_BASE_REVISION = "57bc1340debbe4e348ec549047a763caebe4a977"
_BASE_WEIGHTS_SHA256 = "c8c8abe5914f2543bd6a65019b685dacf25ad39da5f01b680b082876e1947627"


def _write_json(path: Path, value: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _plan(args: argparse.Namespace, data: BamiRef50Data) -> dict:
    snapshot = data.input_hashes["snapshot"]
    if (
        len(data.pairs) != 93_650
        or snapshot["sample.jsonl"] != REF50_SAMPLE_SHA256
        or snapshot["folds.jsonl"] != REF50_FOLDS_SHA256
        or data.record["profile_set_sha256"] != REF50_PROFILES_SHA256
    ):
        raise ValueError("Training requires the reported v3.3 sample of exactly 93,650 pairs")
    checkpoint = {name: file_sha256(args.checkpoint / name) for name in _CHECKPOINT_FILES}
    if checkpoint["model.safetensors"] != _BASE_WEIGHTS_SHA256:
        raise ValueError("Ref50 requires the pinned pretrained BamiBERT base weights")
    repo = Path(__file__).resolve().parents[1]
    code = [
        "tools/train_bamibert_ref50.py",
        *(
            f"src/modeling/{name}.py"
            for name in (
                "bamibert_engine",
                "bamibert_ref50_data",
                "bamibert_data",
                "applicability_metrics",
            )
        ),
    ]
    environment = {
        "device": args.device,
        "gpu": torch.cuda.get_device_name(args.device) if args.device.startswith("cuda") else None,
        "cuda": torch.version.cuda,
        "python": python_version(),
        "omp_threads": torch.get_num_threads(),
        "libraries": {
            name: version(name) for name in ("numpy", "scikit-learn", "torch", "transformers")
        },
        "uv_lock_sha256": file_sha256(repo / "uv.lock"),
    }
    return {
        "base_checkpoint": "Qualcomm-AI-Research/BamiBERT",
        "base_checkpoint_revision": _BASE_REVISION,
        "base_checkpoint_sha256": checkpoint,
        "evaluation": "grouped_out_of_fold",
        "labels": list(LABELS),
        "label_origin": "constraint_rule",
        "audience_source": "human",
        "weighting": "event",
        "sampling": "all fit pairs",
        "config": _CONFIG | {"max_length": _MAX_LENGTH, "batch_size": args.batch_size},
        "seeds": sorted(data.folds),
        "fold_count": 5,
        "pairs_per_seed": len(data.pairs),
        "fit_and_evaluation_inputs_sha256": data.input_hashes,
        "dataset_release": args.split_dir.name,
        "environment": environment,
        "git_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=repo
        ).strip(),
        "code_sha256": {name: file_sha256(repo / name) for name in code},
    }


def _fit_fold(engine, encoded, label_ids, data, train, held, seed, fold, destination) -> dict:
    stage = Path(mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    print(f"Seed {seed} fold {fold}: fit {len(train):,}, score {len(held):,}", flush=True)
    try:
        model, fit = engine.fit(encoded, label_ids, train, **_CONFIG, seed=seed)
        started = perf_counter()
        probabilities = engine.predict(model, encoded, held)
        predict_seconds = perf_counter() - started
        guesses = np.asarray(LABELS)[probabilities.argmax(axis=1)]
        selected = [data.pairs[index] for index in held]
        gold = [row.label for row in selected]
        metrics = compute_metrics(
            gold, guesses, event_weights([(row.doc_id, row.event_id) for row in selected])
        )
        if seed == 42 and fold == 0:
            engine.save(model, stage / "checkpoint")
        del model
        with (stage / "predictions.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for pair, guess, values in zip(
                selected, guesses.tolist(), probabilities.tolist(), strict=True
            ):
                row = pair.metadata() | {
                    "seed": seed,
                    "fold": fold,
                    "predicted_label": guess,
                    "probabilities": dict(zip(LABELS, values, strict=True)),
                }
                stream.write(json.dumps(row, allow_nan=False) + "\n")
        fit_record = fit | {
            "seed": seed,
            "fold": fold,
            "train_groups": len({data.pairs[index].group_id for index in train}),
            "held_out_groups": len({row.group_id for row in selected}),
            "held_out_pairs": len(selected),
            "predict_seconds": predict_seconds,
            "metrics": metrics,
            "output_sha256": {
                path.relative_to(stage).as_posix(): file_sha256(path)
                for path in sorted(stage.rglob("*"))
                if path.is_file()
            },
        }
        _write_json(stage / "fit.json", fit_record)
        stage.rename(destination)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    print(
        f"Seed {seed} fold {fold}: fit {fit['fit_seconds']:.1f}s, "
        f"score {predict_seconds:.1f}s, Macro-F1 {metrics['macro_f1']:.4f}",
        flush=True,
    )
    return fit_record


def _run(args: argparse.Namespace) -> None:
    started_at = datetime.now(UTC)
    started = perf_counter()
    data = load_ref50_data(args.split_dir, args.snapshot)
    plan = _plan(args, data)
    plan_path = args.output / "plan.json"
    if plan_path.exists():
        previous = _read_json(plan_path)
        if previous["plan"] != plan:
            raise ValueError("Existing run plan disagrees with the inputs, code, or settings")
        start_time = previous["started_at"]
    else:
        if any(entry.name != ".run.lock" for entry in args.output.iterdir()):
            raise ValueError("A new BamiBERT run requires an empty output directory")
        start_time = started_at.isoformat()
        _write_json(plan_path, {"started_at": start_time, "plan": plan})

    engine = BamiEngine(
        args.checkpoint, max_length=_MAX_LENGTH, batch_size=args.batch_size, device=args.device
    )
    encoded = engine.encode(
        [row.context for row in data.pairs], [row.profile_text for row in data.pairs]
    )
    labels = np.array([LABELS.index(row.label) for row in data.pairs], dtype=np.int64)
    directories = []
    fits = {}
    for seed, mapping in sorted(data.folds.items()):
        membership = np.array([mapping[row.group_id] for row in data.pairs])
        seed_fits = []
        for fold in range(5):
            destination = args.output / f"seed-{seed}-fold-{fold}"
            held = np.flatnonzero(membership == fold)
            train = np.flatnonzero(membership != fold)
            if not len(held) or set(labels[train]) != set(range(len(LABELS))):
                raise ValueError(f"Seed {seed} fold {fold} is empty or lacks a fit label")
            if destination.exists():
                fit = _read_json(destination / "fit.json")
                expected = (seed, fold, len(train), len(held))
                actual = tuple(
                    fit[name] for name in ("seed", "fold", "training_pairs", "held_out_pairs")
                )
                if actual != expected or any(
                    file_sha256(destination / filename) != digest
                    for filename, digest in fit["output_sha256"].items()
                ):
                    raise ValueError(f"Inconsistent completed fold {seed}/{fold}")
                print(f"Seed {seed} fold {fold}: verified completed fold", flush=True)
            else:
                fit = _fit_fold(engine, encoded, labels, data, train, held, seed, fold, destination)
            seed_fits.append(fit)
            directories.append(destination)
        fits[str(seed)] = seed_fits

    predictions = args.output / "oof_predictions.jsonl"
    temporary = predictions.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        for directory in directories:
            with (directory / "predictions.jsonl").open("rb") as source:
                shutil.copyfileobj(source, stream)
    temporary.replace(predictions)
    record = plan | {
        "started_at": start_time,
        "finished_at": datetime.now(UTC).isoformat(),
        "fits": fits,
        "runtime_seconds": {
            "final_process_wall": perf_counter() - started,
            "sum_fit": sum(fit["fit_seconds"] for fold_fits in fits.values() for fit in fold_fits),
            "sum_predict": sum(
                fit["predict_seconds"] for fold_fits in fits.values() for fit in fold_fits
            ),
        },
        "output_sha256": {
            "oof_predictions.jsonl": file_sha256(predictions),
            **{f"{path.name}/fit.json": file_sha256(path / "fit.json") for path in directories},
        },
    }
    _write_json(args.output / "record.json", record)
    print(f"Completed {len(directories)} folds: {args.output}", flush=True)


def main() -> None:
    """Run or resume fixed five-fold training with validated local inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split-dir", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args()
    if any(
        args.output.resolve().is_relative_to(path.resolve())
        for path in (args.split_dir, args.snapshot, args.checkpoint)
    ):
        parser.error("output must be outside the dataset and checkpoint directories")
    torch.set_num_threads(2)
    args.output.mkdir(parents=True, exist_ok=True)
    lock = args.output / ".run.lock"
    with lock.open("x", encoding="ascii") as stream:
        stream.write(str(os.getpid()))
    try:
        _run(args)
    finally:
        lock.unlink()


if __name__ == "__main__":
    main()
