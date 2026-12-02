"""Select MLP settings on grouped training folds and score fixed validation pairs."""

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.metadata import version
from os import cpu_count, getenv
from pathlib import Path
from platform import machine, python_version, system
from statistics import fmean, pstdev
from tempfile import TemporaryDirectory
from time import perf_counter
from warnings import catch_warnings, simplefilter

import numpy as np
from scipy.sparse import csr_matrix
from sklearn.exceptions import ConvergenceWarning
from sklearn.model_selection import GroupKFold
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import MaxAbsScaler
from smartnotice.io import file_sha256, write_jsonl
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.modeling.applicability_training import (
    DEFAULT_SEEDS,
    load_applicability_data,
    validate_applicability_seeds,
)
from smartnotice.preprocessing.split import DEFAULT_SEED

_LOGGER = logging.getLogger(__name__)
_FOLD_COUNT = 3
_TUNED_ADAM = {"learning_rate_init": 0.003, "batch_size": 512, "max_iter": 450}
_MLP_CONFIGS = {
    "baseline": {"hidden_layer_sizes": (32,), "max_iter": 300},
    "adam32": _TUNED_ADAM | {"hidden_layer_sizes": (32,), "alpha": 0.001},
    "adam64": _TUNED_ADAM | {"hidden_layer_sizes": (64,), "alpha": 0.001},
    "adam64_l2": _TUNED_ADAM | {"hidden_layer_sizes": (64,), "alpha": 0.01},
}


def _fit_mlp(
    matrix: csr_matrix, labels: np.ndarray, parameters: dict, seed: int
) -> tuple[MLPClassifier, dict]:
    estimator = MLPClassifier(
        **({"n_iter_no_change": 20, "early_stopping": False} | parameters), random_state=seed
    )
    started = perf_counter()
    with catch_warnings(record=True) as caught:
        simplefilter("always", ConvergenceWarning)
        estimator.fit(matrix, labels)
    result = {
        "fit_seconds": perf_counter() - started,
        "iterations": int(estimator.n_iter_),
        "training_loss": float(estimator.loss_),
        "warnings": [
            {"category": warning.category.__name__, "message": str(warning.message)}
            for warning in caught
        ],
    }
    return estimator, result


def _select_configuration(
    matrix: csr_matrix, labels: np.ndarray, groups: np.ndarray, weights: np.ndarray
) -> tuple[dict, list[dict]]:
    if len(set(groups)) < _FOLD_COUNT:
        raise ValueError(f"MLP tuning requires at least {_FOLD_COUNT} distinct train groups")
    folds = []
    assignments = []
    for fold, (fit, held) in enumerate(GroupKFold(_FOLD_COUNT).split(matrix, labels, groups)):
        if set(labels[fit]) != set(LABELS):
            raise ValueError(f"Train fold {fold} does not cover all three applicability labels")
        scaler = MaxAbsScaler()
        folds.append(
            (scaler.fit_transform(matrix[fit]), labels[fit], scaler.transform(matrix[held]), held)
        )
        assignments.extend(
            {"group_id": str(group), "fold": fold} for group in sorted(set(groups[held]))
        )

    candidates = {}
    for name, parameters in _MLP_CONFIGS.items():
        pooled = np.empty(len(labels), dtype=labels.dtype)
        fit_records = []
        for fold, (train, train_labels, held_out, held) in enumerate(folds):
            model, fit_record = _fit_mlp(train, train_labels, parameters, DEFAULT_SEED)
            pooled[held] = model.predict(held_out)
            score = compute_metrics(labels[held], pooled[held], weights[held])
            fit_records.append(fit_record | {"fold": fold, "macro_f1": score["macro_f1"]})
            _LOGGER.info(
                "Train CV %s fold %d/%d: Macro-F1 %.4f, %.1f s",
                name,
                fold + 1,
                _FOLD_COUNT,
                score["macro_f1"],
                fit_record["fit_seconds"],
            )
        score = compute_metrics(labels, pooled, weights)
        candidates[name] = {
            "parameters": model.get_params(deep=False),
            "folds": fit_records,
            "oof_macro_f1": score["macro_f1"],
        }
    selected = max(candidates, key=lambda name: candidates[name]["oof_macro_f1"])
    return {
        "selection_split": "train",
        "method": "GroupKFold",
        "fold_count": _FOLD_COUNT,
        "cv_seed": DEFAULT_SEED,
        "metric": "event_weighted_pooled_oof_macro_f1",
        "tie_break": "first declared candidate",
        "selected": selected,
        "candidates": candidates,
    }, assignments


def tune_applicability_mlp(
    features_dir: Path, output_dir: Path, *, seeds: Sequence[int] = DEFAULT_SEEDS
) -> dict:
    """Choose an MLP on grouped train folds and score its refits on validation.

    Require structured features and at least three train groups. Write the
    selection, fold assignments, pair predictions, scores, and timing record
    to a new directory. Return the final validation metrics.
    """
    started_at = datetime.now(UTC)
    started = perf_counter()
    features_dir = features_dir.resolve()
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"MLP tuning output already exists: {output_dir}")
    if output_dir.resolve().is_relative_to(features_dir):
        raise ValueError("MLP tuning output must be outside the feature directory")
    seeds = validate_applicability_seeds(seeds)
    data = load_applicability_data(features_dir)
    source = data.record
    if source.get("tfidf") is not False:
        raise ValueError("MLP tuning requires structured features with TF-IDF disabled")
    train, train_rows = data.partitions["train"]
    labels_train = np.asarray([row.label for row in train_rows])
    groups = np.asarray([row.group_id for row in train_rows])
    cv_started = perf_counter()
    selection, folds = _select_configuration(
        train,
        labels_train,
        groups,
        event_weights([(row.doc_id, row.event_id) for row in train_rows]),
    )
    cv_seconds = perf_counter() - cv_started
    selected = selection["selected"]
    _LOGGER.info("Selected %s on train (%.1f s CV)", selected, cv_seconds)

    final_started = perf_counter()
    validation, validation_rows = data.partitions["validation"]
    labels = [row.label for row in validation_rows]
    weights = event_weights([(row.doc_id, row.event_id) for row in validation_rows])
    scaler = MaxAbsScaler()
    x_train = scaler.fit_transform(train)
    x_validation = scaler.transform(validation)
    prediction_rows = [row.model_dump() for row in validation_rows]
    by_seed, fits = {}, {}
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".applicability-tune-", dir=output_dir.parent) as temporary:
        staging = Path(temporary)
        with (staging / "predictions.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for seed in seeds:
                model, fit = _fit_mlp(x_train, labels_train, _MLP_CONFIGS[selected], seed)
                columns = [list(model.classes_).index(label) for label in LABELS]
                probabilities = model.predict_proba(x_validation)[:, columns]
                if not np.isfinite(probabilities).all():
                    raise ValueError(f"MLP seed {seed} returned nonfinite probabilities")
                guesses = np.asarray(LABELS)[probabilities.argmax(axis=1)]
                by_seed[str(seed)] = compute_metrics(labels, guesses, weights)
                fits[str(seed)] = fit
                for row, guess, values in zip(
                    prediction_rows, guesses.tolist(), probabilities.tolist(), strict=True
                ):
                    prediction = row | {
                        "model": "mlp",
                        "seed": seed,
                        "predicted_label": guess,
                        "probabilities": dict(zip(LABELS, values, strict=True)),
                    }
                    stream.write(json.dumps(prediction) + "\n")
                _LOGGER.info("Full train MLP seed %d: %.1f s", seed, fit["fit_seconds"])

        summary = {}
        for name in ("macro_f1", "applies_recall"):
            values = [score[name] for score in by_seed.values()]
            summary[name] = {"mean": fmean(values), "std": pstdev(values)}
        metrics = {
            "label_order": list(LABELS),
            "label_origin": source["label_origin"],
            "evaluation_split": "validation",
            "weighting": "event",
            "seeds": list(seeds),
            "splits": data.inventory,
            "models": {"mlp": {"by_seed": by_seed, "summary": summary}},
        }
        for name, payload in (("metrics.json", metrics), ("selection.json", selection)):
            (staging / name).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        write_jsonl(staging / "folds.jsonl", folds)
        names = ("metrics.json", "predictions.jsonl", "selection.json", "folds.jsonl")
        record = {
            "started_at": started_at.isoformat(),
            "dataset_release": source["dataset_release"],
            "profile_set_sha256": source["profile_set_sha256"],
            "source_review": source.get("source_review", {}),
            "audience_source": source["audience_source"],
            "label_origin": source["label_origin"],
            "evaluation_split": metrics["evaluation_split"],
            "weighting": metrics["weighting"],
            "seeds": list(seeds),
            "splits": data.inventory,
            "selected": selected,
            "feature_count": data.feature_count,
            "features_sha256": data.input_hashes,
            "source_sha256": source.get("source_sha256", {}),
            "scaler": {
                "name": "MaxAbsScaler",
                "fit_split": "train",
                "scale": scaler.scale_.tolist(),
            },
            "models": {
                "mlp": {
                    "estimator": "MLPClassifier",
                    "parameters": {
                        key: value
                        for key, value in model.get_params(deep=False).items()
                        if key != "random_state"
                    },
                    "by_seed": fits,
                }
            },
            "runtime_seconds": {
                "train_cv": cv_seconds,
                "final_refit_and_scoring": perf_counter() - final_started,
                "total": perf_counter() - started,
            },
            "environment": {
                "python_version": python_version(),
                "library_versions": {
                    name: version(name) for name in ("numpy", "scipy", "scikit-learn")
                },
                "system": system(),
                "machine": machine(),
                "cpu_count": cpu_count(),
                "thread_environment": {
                    key: getenv(key)
                    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
                },
                "uv_lock_sha256": file_sha256(Path("uv.lock"))
                if Path("uv.lock").is_file()
                else None,
            },
            "code_sha256": {
                name: file_sha256(Path(__file__).with_name(name))
                for name in (
                    Path(__file__).name,
                    "applicability_training.py",
                    "applicability_metrics.py",
                )
            },
            "output_sha256": {name: file_sha256(staging / name) for name in names},
        }
        (staging / "record.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"MLP tuning output already exists: {output_dir}")
        staging.rename(output_dir)
    return metrics
