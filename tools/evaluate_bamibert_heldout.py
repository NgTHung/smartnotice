"""Fit and freeze BamiBERT, then score the v3.3 held-out sample once."""

import argparse
import json
import os
import subprocess
from collections import Counter, defaultdict
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import torch
from score_bamibert_ref50 import _calibration, _index_predictions
from smartnotice.io import file_sha256, verify_file_hashes
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.modeling.bamibert_data import BamiPair, _inventory
from smartnotice.modeling.bamibert_decision import (
    choose_threshold,
    fit_temperature,
    selective_metrics,
    temperature_nll,
    temperature_probabilities,
)
from smartnotice.modeling.bamibert_engine import BamiEngine
from smartnotice.modeling.bamibert_heldout_data import load_heldout_pairs
from smartnotice.modeling.bamibert_ref50_data import (
    REF50_FOLDS_SHA256,
    REF50_PROFILES_SHA256,
    REF50_SAMPLE_SHA256,
    BamiRef50Data,
    load_ref50_data,
)
from smartnotice.preprocessing.split import DEFAULT_SEED

_GROUPS_SHA256 = "af16dbc450a1500e4b2feb5ca20183f0c148c5b2ad7c9a7c28ee60758bf7d930"
_SEED = DEFAULT_SEED
_CV_SEEDS = (42, 43, 44)
_RISK_LIMIT = 0.05
_CONFIG = {"encoder_layers": 1, "learning_rate": 1e-4, "epochs": 2}
_REVISION = "57bc1340debbe4e348ec549047a763caebe4a977"
_REPO = Path(__file__).resolve().parents[1]
_LABEL_ID = {name: i for i, name in enumerate(LABELS)}


def _write_json(path: Path, value: dict) -> None:
    path.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n"
    )


def _write_rows(path: Path, rows) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, allow_nan=False) + "\n")


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=_REPO)


def _load_development(
    args: argparse.Namespace,
) -> tuple[list[BamiPair], list[BamiPair], BamiRef50Data]:
    data = load_ref50_data(args.split_dir, args.snapshot)
    hashes = data.input_hashes["snapshot"]
    if (
        hashes["sample.jsonl"] != REF50_SAMPLE_SHA256
        or hashes["folds.jsonl"] != REF50_FOLDS_SHA256
        or data.record["profile_set_sha256"] != REF50_PROFILES_SHA256
        or len(data.pairs) != 93_650
    ):
        raise ValueError("Final fit requires the exact v3.3 development sample")
    groups_path = args.heldout / "calibration_groups.json"
    if file_sha256(groups_path) != _GROUPS_SHA256:
        raise ValueError("Calibration groups do not match the shared split")
    group_record = json.loads(groups_path.read_bytes())
    names = set(group_record["groups"])
    if (
        len(names) != 36
        or len(group_record["groups"]) != 36
        or group_record["reference_sample_sha256"] != REF50_SAMPLE_SHA256
        or not names.issubset(data.folds[_SEED])
    ):
        raise ValueError("Invalid calibration group assignment")
    calibration = [pair for pair in data.pairs if pair.group_id in names]
    pool = [pair for pair in data.pairs if pair.group_id not in names]
    inventory = _inventory(calibration)
    if (inventory["events"], inventory["groups"], len(calibration), len(pool)) != (
        164,
        36,
        8200,
        85450,
    ):
        raise ValueError("Unexpected fit or calibration sample size")
    return pool, calibration, data


def _sample_training(pool: list[BamiPair], cap: int | None) -> list[BamiPair]:
    if cap is None:
        return pool
    cells = defaultdict(list)
    for index, pair in enumerate(pool):
        cells[pair.doc_id, pair.event_id, pair.label].append(index)
    rng = Random(_SEED)
    kept = [index for cell in cells.values() for index in rng.sample(cell, min(cap, len(cell)))]
    return [pool[index] for index in sorted(kept)]


def _encode(engine: BamiEngine, rows: list[BamiPair]):
    return engine.encode([row.context for row in rows], [row.profile_text for row in rows])


def _labels(rows: list[BamiPair]) -> np.ndarray:
    return np.array([_LABEL_ID[row.label] for row in rows], dtype=np.int64)


def _macro(rows: list[BamiPair], outputs: np.ndarray) -> float:
    weights = event_weights([(row.doc_id, row.event_id) for row in rows])
    return compute_metrics(
        [row.label for row in rows], np.asarray(LABELS)[outputs.argmax(axis=1)], weights
    )["macro_f1"]


def _engine(checkpoint: Path) -> BamiEngine:
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported(including_emulation=False):
        raise ValueError("The fixed experiment needs CUDA with native bfloat16 support")
    return BamiEngine(checkpoint, max_length=128, batch_size=128)


def _fit(args: argparse.Namespace, stage: Path) -> None:
    pool, calibration, data = _load_development(args)
    cv_record_path = args.cv / "record.json"
    cv_record = json.loads(cv_record_path.read_bytes())
    cv_oof = args.cv / "oof_predictions.jsonl"
    oof_hash = verify_file_hashes(
        args.cv, cv_record["output_sha256"], (cv_oof.name,), "Development OOF"
    )[cv_oof.name]
    if (
        cv_record["base_checkpoint_revision"] != _REVISION
        or cv_record["fit_and_evaluation_inputs_sha256"] != data.input_hashes
        or cv_record["seeds"] != list(_CV_SEEDS)
        or cv_record["config"] != (_CONFIG | {"max_length": 128, "batch_size": 128})
    ):
        raise ValueError("Development run configuration disagrees with the fixed final fit")
    base_hashes = verify_file_hashes(
        args.checkpoint,
        cv_record["base_checkpoint_sha256"],
        tuple(cv_record["base_checkpoint_sha256"]),
        "BamiBERT base",
    )
    seed_scores = _index_predictions(cv_oof, [pair.metadata() for pair in data.pairs], data.folds)[
        _SEED
    ]
    development_labels = _labels(data.pairs)
    tau, curve = choose_threshold(seed_scores, development_labels, _RISK_LIMIT)
    oof_policy = selective_metrics(
        seed_scores, development_labels, [pair.group_id for pair in data.pairs], tau
    )
    _write_rows(stage / "risk_coverage.jsonl", curve)
    print(f"OOF seed 42: tau={tau:.9f}, risk={oof_policy['risk']:.4f}", flush=True)

    training = _sample_training(pool, args.pair_cap)
    if len(set(_labels(training))) != len(LABELS):
        raise ValueError("Final fit requires all three classes")
    monitored = np.array(
        sorted(Random(_SEED).sample(range(len(training)), min(5000, len(training))))
    )
    monitored_pairs = [training[index] for index in monitored]
    train_indices = np.arange(len(training))
    cal_indices = np.arange(len(calibration))
    cal_labels = _labels(calibration)
    engine = _engine(args.checkpoint)
    train_inputs = _encode(engine, training)
    cal_inputs = _encode(engine, calibration)
    epochs = []
    cal_logits = None

    def observe(model, epoch: int, loss: float) -> None:
        nonlocal cal_logits
        cal_logits = engine.predict(model, cal_inputs, cal_indices, return_logits=True)
        fit_logits = engine.predict(model, train_inputs, monitored, return_logits=True)
        measurement = {
            "epoch": epoch,
            "training_loss": loss,
            "training_macro_f1": _macro(monitored_pairs, fit_logits),
            "calibration_nll": temperature_nll(cal_logits, cal_labels, 1.0),
            "calibration_macro_f1": _macro(calibration, cal_logits),
        }
        print(json.dumps(measurement), flush=True)
        epochs.append(measurement)

    print(f"Final fit: {len(training)} of {len(pool)} eligible pairs", flush=True)
    model, fit = engine.fit(
        train_inputs, _labels(training), train_indices, **_CONFIG, seed=_SEED, on_epoch_end=observe
    )
    if fit["trainable_parameters"] != 7_680_771 or cal_logits is None:
        raise ValueError("Final fit did not produce the expected model and calibration logits")
    engine.save(model, stage / "checkpoint")
    checkpoint_hashes = {path.name: file_sha256(path) for path in (stage / "checkpoint").iterdir()}
    temperature, grid_nll = fit_temperature(cal_logits, cal_labels)
    cal_raw = torch.from_numpy(cal_logits).softmax(dim=1).numpy()
    cal_policy = selective_metrics(
        cal_raw, cal_labels, [pair.group_id for pair in calibration], tau
    )
    _write_json(
        stage / "fit.json",
        fit | {"epochs": epochs, "monitored_training_pairs": len(monitored_pairs)},
    )
    monitored_indices = set(monitored)
    _write_rows(
        stage / "fit_rows.jsonl",
        (
            pair.metadata() | {"training_monitor": index in monitored_indices}
            for index, pair in enumerate(training)
        ),
    )
    record = {
        "frozen_at": datetime.now(UTC).isoformat(),
        "git_commit": _git("rev-parse", "HEAD").decode().strip(),
        "git_dirty": bool(_git("status", "--porcelain")),
        "seed": _SEED,
        "checkpoint_revision": _REVISION,
        "base_checkpoint_sha256": base_hashes,
        "fitted_checkpoint_sha256": checkpoint_hashes,
        "sample_sha256": REF50_SAMPLE_SHA256,
        "profile_set_sha256": REF50_PROFILES_SHA256,
        "release_assignments_sha256": data.input_hashes["release"]["assignments.jsonl"],
        "calibration_groups_sha256": _GROUPS_SHA256,
        "oof_predictions_sha256": oof_hash,
        "eligible_training_pairs": len(pool),
        "training": _inventory(training),
        "calibration": _inventory(calibration)
        | {
            "macro_f1": _macro(calibration, cal_logits),
            "probability_metrics_raw": _calibration(cal_labels, cal_raw),
            "probability_metrics_scaled": _calibration(
                cal_labels, temperature_probabilities(cal_logits, temperature)
            ),
            "decision": cal_policy,
        },
        "model_config": _CONFIG | {"batch_size": 128, "max_length": 128, "pair_cap": args.pair_cap},
        "T": temperature,
        "temperature_grid": {"min": 0.05, "max": 20, "points": 1001, "nll": grid_nll},
        "tau": tau,
        "risk_limit": _RISK_LIMIT,
        "oof_decision": oof_policy,
        "fit_sha256": file_sha256(stage / "fit.json"),
        "fit_rows_sha256": file_sha256(stage / "fit_rows.jsonl"),
        "risk_coverage_sha256": file_sha256(stage / "risk_coverage.jsonl"),
        "gpu": torch.cuda.get_device_name(),
        "cuda": torch.version.cuda,
        "versions": {name: version(name) for name in ("torch", "transformers", "numpy", "scipy")},
        "uv_lock_sha256": file_sha256(_REPO / "uv.lock"),
    }
    _write_json(stage / "final_record.json", record)


def _frozen(args: argparse.Namespace) -> tuple[dict, Path, str]:
    marker = args.freeze_file.resolve().relative_to(_REPO).as_posix()
    payload = (args.run / "final_record.json").read_bytes()
    if _git("show", f"HEAD:{marker}") != payload:
        raise ValueError("Commit the matching final_record.json before scoring held-out pairs")
    record = json.loads(payload)
    checkpoint = args.run / "checkpoint"
    hashes = record["fitted_checkpoint_sha256"]
    verify_file_hashes(checkpoint, hashes, tuple(hashes), "Frozen checkpoint")
    return record, checkpoint, file_sha256(args.run / "final_record.json")


def _predict(args: argparse.Namespace, stage: Path) -> None:
    record, checkpoint, frozen_hash = _frozen(args)
    pairs, split, hashes = load_heldout_pairs(
        args.split_dir, args.heldout, record["release_assignments_sha256"]
    )
    engine = _engine(checkpoint)
    model = engine.load(checkpoint)
    probs = engine.predict(model, _encode(engine, pairs), np.arange(len(pairs)))
    predictions = stage / "heldout_predictions.jsonl"
    _write_rows(
        predictions,
        (
            {
                "doc_id": row.doc_id,
                "event_id": row.event_id,
                "profile_id": row.profile_id,
                "split": split[row.doc_id],
                "seed": _SEED,
                "label": row.label,
                "probabilities": dict(zip(LABELS, values, strict=True)),
            }
            for row, values in zip(pairs, probs.tolist(), strict=True)
        ),
    )
    _write_json(
        stage / "scoring_record.json",
        {
            "scored_at": datetime.now(UTC).isoformat(),
            "final_record_sha256": frozen_hash,
            "freeze_commit": _git(
                "log",
                "-1",
                "--format=%H",
                "--",
                args.freeze_file.resolve().relative_to(_REPO).as_posix(),
            )
            .decode()
            .strip(),
            "seed": _SEED,
            "label_origin": "constraint_rule on machine-assisted reference annotations",
            "pairs": dict(Counter(split[row.doc_id] for row in pairs)),
            "inputs_sha256": hashes,
            "heldout_predictions_sha256": file_sha256(predictions),
        },
    )


def _latency(args: argparse.Namespace) -> None:
    _, calibration, _ = _load_development(args)
    _, checkpoint, frozen_hash = _frozen(args)
    engine = _engine(checkpoint)
    model = engine.load(checkpoint)
    events = defaultdict(list)
    for row in calibration:
        events[row.doc_id, row.event_id].append(row)
    requests = Random(_SEED).choices(list(events.values()), k=520)
    indices = np.arange(50)
    timings = []
    for index, rows in enumerate(requests):
        if index == 20:
            torch.cuda.reset_peak_memory_stats()
        torch.cuda.synchronize()
        started = perf_counter()
        engine.predict(model, _encode(engine, rows), indices)
        torch.cuda.synchronize()
        timings.append((perf_counter() - started) * 1000)
    p50, p95 = np.percentile(timings[20:], (50, 95)) / 50
    _write_json(
        args.run / "latency.json",
        {
            "seed": _SEED,
            "final_record_sha256": frozen_hash,
            "warmup_requests": 20,
            "timed_requests": 500,
            "profiles_per_request": 50,
            "event_source": "development calibration groups",
            "procedure": "Tokenization, device transfer and softmax, synced CUDA wall time",
            "gpu": torch.cuda.get_device_name(),
            "peak_allocated_cuda_bytes": torch.cuda.max_memory_allocated(),
            "p50_ms_per_pair": float(p50),
            "p95_ms_per_pair": float(p95),
            "request_ms": timings[20:],
        },
    )


def main() -> None:
    """Run a development-only fit, one frozen held-out pass, or the latency benchmark."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("fit", "predict", "latency"))
    parser.add_argument("--pair-cap", type=int)
    for name in ("split-dir", "heldout", "run"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("snapshot", "cv", "checkpoint", "freeze-file"):
        parser.add_argument(f"--{name}", type=Path)
    args = parser.parse_args()
    required = {
        "fit": ("snapshot", "cv", "checkpoint"),
        "predict": ("freeze-file",),
        "latency": ("snapshot", "freeze-file"),
    }
    for option in required[args.phase]:
        if getattr(args, option.replace("-", "_")) is None:
            parser.error(f"{args.phase} requires --{option}")
    torch.set_num_threads(2)
    if args.phase == "latency":
        if (args.run / "latency.json").exists():
            raise FileExistsError("Latency measurements already exist")
        _latency(args)
        return
    destination = args.run if args.phase == "fit" else args.run / "heldout"
    if destination.exists():
        raise FileExistsError(f"Run output already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    lock = destination.with_name(destination.name + ".lock")
    with lock.open("x", encoding="ascii") as stream:
        stream.write(str(os.getpid()))
    try:
        with TemporaryDirectory(prefix=".bamibert-", dir=destination.parent) as temp:
            stage = Path(temp) / "result"
            stage.mkdir()
            (_fit if args.phase == "fit" else _predict)(args, stage)
            stage.rename(destination)
    finally:
        lock.unlink()


if __name__ == "__main__":
    main()
