"""Fit and score three classifiers on a frozen applicability feature export."""

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from os import cpu_count
from pathlib import Path
from platform import machine, python_version, system
from statistics import fmean, pstdev
from tempfile import TemporaryDirectory
from time import perf_counter
from warnings import catch_warnings, simplefilter

import numpy as np
from scipy.sparse import csr_matrix, isspmatrix_csr, load_npz
from sklearn.ensemble import RandomForestClassifier
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import MaxAbsScaler
from smartnotice.io import file_sha256, read_jsonl, verify_file_hashes
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.preprocessing.split import DEFAULT_SEED
from smartnotice.schemas import Applicability, Record

DEFAULT_SEEDS = (DEFAULT_SEED, DEFAULT_SEED + 1, DEFAULT_SEED + 2)
_SPLITS = ("train", "validation")
_FEATURE_FILES = (
    "feature_names.json",
    *(f"{split}/{name}" for split in _SPLITS for name in ("rows.jsonl", "features.npz")),
)
_MODELS = (
    ("logreg", LogisticRegression, {"solver": "lbfgs", "C": 1.0, "max_iter": 1000}),
    (
        "random_forest",
        RandomForestClassifier,
        {"n_estimators": 100, "max_depth": 12, "min_samples_leaf": 5, "n_jobs": 1},
    ),
    (
        "mlp",
        MLPClassifier,
        {
            "hidden_layer_sizes": (32,),
            "activation": "relu",
            "solver": "adam",
            "early_stopping": False,
            "max_iter": 300,
            "n_iter_no_change": 20,
        },
    ),
)


class _PairRow(Record):
    doc_id: str
    event_id: str
    profile_id: str
    group_id: str
    label: Applicability


@dataclass(frozen=True)
class ApplicabilityData:
    """Hold verified feature partitions, pair inventories, and source provenance."""

    partitions: dict[str, tuple[csr_matrix, list[_PairRow]]]
    feature_count: int
    inventory: dict
    record: dict
    input_hashes: dict[str, str]


def _load_partition(
    features_dir: Path, split: str, feature_count: int, expected: object
) -> tuple[csr_matrix, list[_PairRow]]:
    matrix = load_npz(features_dir / split / "features.npz")
    rows = [_PairRow.model_validate(row) for row in read_jsonl(features_dir / split / "rows.jsonl")]
    if (
        not rows
        or matrix.shape != (len(rows), feature_count)
        or expected != {"rows": len(rows), "features": feature_count}
    ):
        raise ValueError(f"{split} features do not match their row metadata or recorded shape")
    if not isspmatrix_csr(matrix) or not np.isfinite(matrix.data).all():
        raise ValueError(f"{split} features must be a finite CSR matrix")
    if len({(row.doc_id, row.event_id, row.profile_id) for row in rows}) != len(rows):
        raise ValueError(f"{split} has duplicate applicability pair IDs")
    document_groups: dict[str, str] = {}
    for row in rows:
        if document_groups.setdefault(row.doc_id, row.group_id) != row.group_id:
            raise ValueError(f"{split} document {row.doc_id} belongs to multiple groups")
    return matrix, rows


def _inventory(rows: Sequence[_PairRow]) -> dict:
    labels = Counter(row.label for row in rows)
    return {
        "documents": len({row.doc_id for row in rows}),
        "groups": len({row.group_id for row in rows}),
        "events": len({(row.doc_id, row.event_id) for row in rows}),
        "pairs": len(rows),
        "labels": {label: labels[label] for label in LABELS},
    }


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def validate_applicability_seeds(seeds: Sequence[int]) -> tuple[int, ...]:
    """Return distinct seeds in input order or raise ValueError for invalid seeds."""
    seeds = tuple(seeds)
    if (
        not seeds
        or any(type(seed) is not int or not 0 <= seed < 2**32 for seed in seeds)
        or len(set(seeds)) != len(seeds)
    ):
        raise ValueError("Provide distinct nonnegative 32-bit seeds")
    return seeds


def load_applicability_data(features_dir: Path) -> ApplicabilityData:
    """Verify checksums and load feature rows with disjoint train and validation groups.

    Raise ValueError for a damaged export, invalid split boundaries, or
    training data without all three applicability labels.
    """
    record_bytes = (features_dir / "record.json").read_bytes()
    features = json.loads(record_bytes)
    if not isinstance(features, dict) or features.get("label_origin") != "constraint_rule":
        raise ValueError("Expected a feature export with constraint-rule labels")
    input_hashes = verify_file_hashes(
        features_dir, features.get("output_sha256"), _FEATURE_FILES, "Feature export"
    )
    names = json.loads((features_dir / "feature_names.json").read_bytes())
    if (
        not isinstance(names, list)
        or not names
        or not all(isinstance(name, str) and name for name in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("Feature names must be unique nonempty strings")
    recorded_splits = features.get("splits")
    if not isinstance(recorded_splits, dict) or set(recorded_splits) != set(_SPLITS):
        raise ValueError("A feature export must record train and validation")
    partitions = {
        split: _load_partition(features_dir, split, len(names), recorded_splits[split])
        for split in _SPLITS
    }
    _, train_rows = partitions["train"]
    _, validation_rows = partitions["validation"]
    if {row.group_id for row in train_rows} & {row.group_id for row in validation_rows}:
        raise ValueError("A frozen group appears in both train and validation")
    if {row.doc_id for row in train_rows} & {row.doc_id for row in validation_rows}:
        raise ValueError("A document appears in both train and validation")
    if {row.label for row in train_rows} != set(LABELS):
        raise ValueError("Training pairs must cover all three applicability labels")
    return ApplicabilityData(
        partitions=partitions,
        feature_count=len(names),
        inventory={split: _inventory(rows) for split, (_, rows) in partitions.items()},
        record=features,
        input_hashes={"record.json": sha256(record_bytes).hexdigest(), **input_hashes},
    )


def train_applicability(
    features_dir: Path, output_dir: Path, *, seeds: Sequence[int] = DEFAULT_SEEDS
) -> dict:
    """Fit three classifiers on train and return their silver validation metrics.

    Use a fixed feature export with disjoint document groups. Fit shared
    scaling on train, and write weighted scores, pair predictions, and run
    provenance to a new output directory. Each seed reuses the fixed split.

    Raise ValueError for invalid inputs and FileExistsError for an existing
    destination. A failed run leaves the final output directory absent.
    """
    features_dir = features_dir.resolve()
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"Applicability run output already exists: {output_dir}")
    if output_dir.resolve().is_relative_to(features_dir):
        raise ValueError("Applicability run output must be outside the feature directory")
    seeds = validate_applicability_seeds(seeds)
    started_at = datetime.now(UTC)
    data = load_applicability_data(features_dir)
    features = data.record
    train, train_rows = data.partitions["train"]
    validation, validation_rows = data.partitions["validation"]
    labels_train = np.asarray([row.label for row in train_rows])
    labels_validation = [row.label for row in validation_rows]
    weights = event_weights([(row.doc_id, row.event_id) for row in validation_rows])
    prediction_rows = [row.model_dump() for row in validation_rows]

    scaler = MaxAbsScaler()
    x_train = scaler.fit_transform(train)
    x_validation = scaler.transform(validation)
    metrics = {
        "label_origin": features["label_origin"],
        "label_order": list(LABELS),
        "evaluation_split": "validation",
        "weighting": "event",
        "seeds": list(seeds),
        "splits": data.inventory,
        "models": {},
    }
    fits = {}
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".applicability-run-", dir=output_dir.parent) as temporary:
        staging = Path(temporary)
        with (staging / "predictions.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for name, estimator_class, parameters in _MODELS:
                by_seed = {}
                fits[name] = {"estimator": estimator_class.__name__, "by_seed": {}}
                for seed in seeds:
                    estimator = estimator_class(**parameters, random_state=seed)
                    started = perf_counter()
                    with catch_warnings(record=True) as caught:
                        simplefilter("always", ConvergenceWarning)
                        estimator.fit(x_train, labels_train)
                    seconds = perf_counter() - started
                    if "parameters" not in fits[name]:
                        model_config = estimator.get_params(deep=False)
                        model_config.pop("random_state")
                        fits[name]["parameters"] = model_config
                    fits[name]["by_seed"][str(seed)] = {
                        "fit_seconds": seconds,
                        "warnings": [
                            {"category": warning.category.__name__, "message": str(warning.message)}
                            for warning in caught
                        ],
                    }
                    indices = [list(estimator.classes_).index(label) for label in LABELS]
                    probabilities = estimator.predict_proba(x_validation)[:, indices]
                    if not np.isfinite(probabilities).all():
                        raise ValueError(f"{name} seed {seed} returned nonfinite probabilities")
                    predicted = np.asarray(LABELS)[probabilities.argmax(axis=1)]
                    by_seed[str(seed)] = compute_metrics(labels_validation, predicted, weights)
                    for row, guess, distribution in zip(
                        prediction_rows, predicted.tolist(), probabilities.tolist(), strict=True
                    ):
                        prediction = row | {
                            "model": name,
                            "seed": seed,
                            "predicted_label": guess,
                            "probabilities": dict(zip(LABELS, distribution, strict=True)),
                        }
                        stream.write(json.dumps(prediction) + "\n")
                summary = {}
                for metric in ("macro_f1", "applies_recall"):
                    values = [score[metric] for score in by_seed.values()]
                    summary[metric] = {"mean": fmean(values), "std": pstdev(values)}
                metrics["models"][name] = {"by_seed": by_seed, "summary": summary}

        _write_json(staging / "metrics.json", metrics)
        record = {
            "started_at": started_at.isoformat(),
            "dataset_release": features["dataset_release"],
            "profile_set_sha256": features["profile_set_sha256"],
            "source_review": features.get("source_review", {}),
            "audience_source": features["audience_source"],
            "label_origin": features["label_origin"],
            "evaluation_split": metrics["evaluation_split"],
            "weighting": metrics["weighting"],
            "seeds": list(seeds),
            "splits": metrics["splits"],
            "feature_count": data.feature_count,
            "lexicon_sha256": features["lexicon_sha256"],
            "features_sha256": data.input_hashes,
            "source_sha256": features.get("source_sha256", {}),
            "scaler": {
                "name": "MaxAbsScaler",
                "fit_split": "train",
                "scale": scaler.scale_.tolist(),
            },
            "models": fits,
            "environment": {
                "python_version": python_version(),
                "library_versions": {
                    name: version(name) for name in ("numpy", "scipy", "scikit-learn")
                },
                "system": system(),
                "machine": machine(),
                "cpu_count": cpu_count(),
                "uv_lock_sha256": file_sha256(Path("uv.lock"))
                if Path("uv.lock").is_file()
                else None,
            },
            "code_sha256": {
                path.name: file_sha256(path)
                for path in (Path(__file__), Path(__file__).with_name("applicability_metrics.py"))
            },
            "output_sha256": {
                name: file_sha256(staging / name) for name in ("metrics.json", "predictions.jsonl")
            },
        }
        _write_json(staging / "record.json", record)
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"Applicability run output already exists: {output_dir}")
        staging.rename(output_dir)
    return metrics
