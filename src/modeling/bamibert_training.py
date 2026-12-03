"""Fit a local BamiBERT cross-encoder and score the frozen applicability pairs."""

import json
import logging
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from platform import python_version
from random import Random
from statistics import fmean, pstdev
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
from sklearn.model_selection import GroupKFold
from smartnotice.io import file_sha256, write_jsonl
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.modeling.applicability_training import DEFAULT_SEEDS, validate_applicability_seeds
from smartnotice.modeling.bamibert_data import BamiPair, load_bamibert_data
from smartnotice.modeling.bamibert_engine import BamiEngine
from smartnotice.preprocessing.split import DEFAULT_SEED

_LOGGER = logging.getLogger(__name__)
_CONFIGS = {
    "head_only": {"encoder_layers": 0, "learning_rate": 0.0005, "epochs": 2},
    "last_block": {"encoder_layers": 1, "learning_rate": 0.0001, "epochs": 2},
}
_PAIR_CAP = 2
_FOLDS = 3
_MAX_LENGTH = 128
_BASE_FILES = (
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
)


def sample_bamibert_training_pairs(
    rows: Sequence[BamiPair], *, cap: int = _PAIR_CAP, seed: int = DEFAULT_SEED
) -> list[BamiPair]:
    """Keep up to cap profiles per document, event, and silver label in source order."""
    if cap < 1:
        raise ValueError("Training pair cap must be positive")
    cells = defaultdict(list)
    for index, row in enumerate(rows):
        cells[row.doc_id, row.event_id, row.label].append(index)
    rng = Random(seed)
    indices = [index for cell in cells.values() for index in rng.sample(cell, min(cap, len(cell)))]
    return [rows[index] for index in sorted(indices)]


def _event_weights(rows: Sequence[BamiPair]) -> np.ndarray:
    return event_weights([(row.doc_id, row.event_id) for row in rows])


def _class_ids(rows: Sequence[BamiPair]) -> np.ndarray:
    return np.asarray([LABELS.index(row.label) for row in rows], dtype=np.int64)


def _select(
    engine: BamiEngine, encoded, rows: Sequence[BamiPair], label_ids: np.ndarray
) -> tuple[dict, list[dict]]:
    groups = np.asarray([row.group_id for row in rows])
    if len(set(groups)) < _FOLDS:
        raise ValueError("BamiBERT tuning requires at least three distinct train groups")
    weights = _event_weights(rows)
    gold = np.asarray([row.label for row in rows])
    labels = np.asarray(LABELS)
    folds = list(GroupKFold(_FOLDS).split(label_ids, label_ids, groups))
    assignments = [
        {"group_id": str(group), "fold": fold}
        for fold, (_, held) in enumerate(folds)
        for group in sorted(set(groups[held]))
    ]
    candidates = {}
    for name, parameters in _CONFIGS.items():
        fold_records = []
        pooled = np.empty(len(rows), dtype=labels.dtype)
        for fold, (training, held) in enumerate(folds):
            if set(label_ids[training]) != set(range(len(LABELS))):
                raise ValueError(f"Train fold {fold} does not cover all three applicability labels")
            model, fit = engine.fit(encoded, label_ids, training, **parameters, seed=DEFAULT_SEED)
            pooled[held] = labels[engine.predict(model, encoded, held).argmax(axis=1)]
            del model
            score = compute_metrics(gold[held], pooled[held], weights[held])
            fold_records.append({"fold": fold, "fit": fit, "metrics": score})
            _LOGGER.info(
                "Train CV %s fold %d/%d: Macro-F1 %.4f", name, fold + 1, _FOLDS, score["macro_f1"]
            )
        candidates[name] = {
            "parameters": parameters,
            "folds": fold_records,
            "oof_macro_f1": compute_metrics(gold, pooled, weights)["macro_f1"],
        }
    selected = max(candidates, key=lambda name: candidates[name]["oof_macro_f1"])
    return {
        "selection_split": "train",
        "method": "GroupKFold",
        "fold_count": _FOLDS,
        "seed": DEFAULT_SEED,
        "metric": "event_weighted_pooled_oof_macro_f1",
        "selected": selected,
        "candidates": candidates,
    }, assignments


def _save_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def train_bamibert_applicability(
    split_dir: Path,
    snapshot_dir: Path,
    checkpoint: Path,
    output_dir: Path,
    *,
    batch_size: int = 32,
    tune: bool = False,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    device: str = "cuda",
) -> dict:
    """Fine-tune local checkpoint weights and return silver validation metrics.

    Fit the head-only baseline or select a configuration in grouped train
    folds. Sample up to two train pairs per document/event/label and score
    every frozen validation pair. Publish one checkpoint for the first seed
    and checksummed run artifacts in a new directory.
    """
    started_at = datetime.now(UTC)
    started = perf_counter()
    inputs = tuple(path.resolve() for path in (split_dir, snapshot_dir, checkpoint))
    split_dir, snapshot_dir, checkpoint = inputs
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"BamiBERT output already exists: {output_dir}")
    if any(output_dir.resolve().is_relative_to(path) for path in inputs):
        raise ValueError("BamiBERT output must be outside the input directories")
    seeds = validate_applicability_seeds(seeds)
    data = load_bamibert_data(split_dir, snapshot_dir)
    sampled = sample_bamibert_training_pairs(data.partitions["train"])
    labels = _class_ids(sampled)
    if set(labels) != set(range(len(LABELS))):
        raise ValueError("Sampled train must contain all three applicability labels")
    val = data.partitions["validation"]
    gold = [row.label for row in val]
    val_weights = _event_weights(val)
    counts = Counter(row.label for row in sampled)
    splits = data.inventory | {
        "train": data.inventory["train"]
        | {"pairs": len(sampled), "labels": {label: counts[label] for label in LABELS}}
    }
    _LOGGER.info(
        "BamiBERT uses %d sampled train pairs and %d validation pairs", len(sampled), len(val)
    )
    base_hashes = {name: file_sha256(checkpoint / name) for name in _BASE_FILES}
    engine = BamiEngine(checkpoint, max_length=_MAX_LENGTH, batch_size=batch_size, device=device)
    encoded_train = engine.encode(
        [row.context for row in sampled], [row.profile_text for row in sampled]
    )
    cv_started = perf_counter()
    selected = "head_only"
    if tune:
        selection, folds = _select(engine, encoded_train, sampled, labels)
        selected = selection["selected"]
        _LOGGER.info("Selected %s on train groups", selected)
    cv_seconds = perf_counter() - cv_started
    final_started = perf_counter()
    encoded_val = engine.encode([row.context for row in val], [row.profile_text for row in val])
    train_indices = np.arange(len(sampled))
    val_indices = np.arange(len(val))
    predictions = [row.metadata() for row in val]
    by_seed, fits = {}, {}
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".bamibert-applicability-", dir=output_dir.parent) as temporary:
        staging = Path(temporary)
        if tune:
            _save_json(staging / "selection.json", selection)
            write_jsonl(staging / "folds.jsonl", folds)
        write_jsonl(staging / "train_rows.jsonl", [row.metadata() for row in sampled])
        with (staging / "predictions.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for seed in seeds:
                model, fit = engine.fit(
                    encoded_train, labels, train_indices, **_CONFIGS[selected], seed=seed
                )
                probabilities = engine.predict(model, encoded_val, val_indices)
                guesses = np.asarray(LABELS)[probabilities.argmax(axis=1)].tolist()
                score = compute_metrics(gold, guesses, val_weights)
                by_seed[str(seed)] = score
                fits[str(seed)] = fit
                if seed == seeds[0]:
                    engine.save(model, staging / "checkpoint")
                del model
                for row, guess, values in zip(
                    predictions, guesses, probabilities.tolist(), strict=True
                ):
                    stream.write(
                        json.dumps(
                            row
                            | {
                                "model": "bamibert",
                                "seed": seed,
                                "predicted_label": guess,
                                "probabilities": dict(zip(LABELS, values, strict=True)),
                            }
                        )
                        + "\n"
                    )
                _LOGGER.info(
                    "BamiBERT %s seed %d: Macro-F1 %.4f", selected, seed, score["macro_f1"]
                )

        summary = {}
        for name in ("macro_f1", "applies_recall"):
            values = [score[name] for score in by_seed.values()]
            summary[name] = {"mean": fmean(values), "std": pstdev(values)}
        metrics = {
            "label_order": list(LABELS),
            "label_origin": data.record["label_origin"],
            "evaluation_split": "validation",
            "weighting": "event",
            "seeds": list(seeds),
            "splits": splits,
            "models": {"bamibert": {"by_seed": by_seed, "summary": summary}},
        }
        _save_json(staging / "metrics.json", metrics)
        record = {
            "started_at": started_at.isoformat(),
            "dataset_release": data.record["dataset_release"],
            "profile_set_sha256": data.record["profile_set_sha256"],
            "source_review": data.record.get("source_review", {}),
            "audience_source": "human",
            "label_origin": metrics["label_origin"],
            "evaluation_split": metrics["evaluation_split"],
            "weighting": metrics["weighting"],
            "seeds": list(seeds),
            "splits": splits,
            "available_splits": data.inventory,
            "sampling": {"max_pairs_per_event_label": _PAIR_CAP, "seed": DEFAULT_SEED},
            "input_sha256": data.input_hashes,
            "base_checkpoint_sha256": base_hashes,
            "checkpoint_seed": seeds[0],
            "max_length": _MAX_LENGTH,
            "batch_size": batch_size,
            "selected": selected,
            "models": {"bamibert": {"parameters": _CONFIGS[selected], "by_seed": fits}},
            "runtime_seconds": {
                "train_cv": cv_seconds,
                "final_refit_and_scoring": perf_counter() - final_started,
                "total": perf_counter() - started,
            },
            "environment": {
                "device": device,
                "python_version": python_version(),
                "library_versions": {
                    name: version(name)
                    for name in ("numpy", "scikit-learn", "torch", "transformers")
                },
                "uv_lock_sha256": file_sha256(Path("uv.lock"))
                if Path("uv.lock").is_file()
                else None,
            },
            "code_sha256": {
                name: file_sha256(Path(__file__).with_name(name))
                for name in (
                    Path(__file__).name,
                    "bamibert_engine.py",
                    "bamibert_data.py",
                    "applicability_metrics.py",
                )
            },
            "output_sha256": {
                path.relative_to(staging).as_posix(): file_sha256(path)
                for path in sorted(staging.rglob("*"))
                if path.is_file()
            },
        }
        _save_json(staging / "record.json", record)
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"BamiBERT output already exists: {output_dir}")
        staging.rename(output_dir)
    return metrics
