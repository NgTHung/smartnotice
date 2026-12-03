"""Apply a fixed confidence rule to model predictions and score the final labels."""

import json
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib.metadata import version
from math import fsum, isclose
from numbers import Real
from pathlib import Path
from platform import python_version
from statistics import fmean, pstdev
from tempfile import TemporaryDirectory
from typing import Literal

from smartnotice.io import file_sha256, read_jsonl, verify_file_hashes, write_jsonl
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.schemas import Applicability, Record

DEFAULT_DECISION_THRESHOLD = 0.60


class _ModelPrediction(Record):
    doc_id: str
    event_id: str
    profile_id: str
    group_id: str
    label: Applicability
    predicted_label: Applicability
    model: Literal["mlp", "bamibert"]
    seed: int
    probabilities: dict[Applicability, float]


def _validate_threshold(threshold: float) -> None:
    if isinstance(threshold, bool) or not isinstance(threshold, Real) or not 0 <= threshold <= 1:
        raise ValueError("Decision threshold must be a probability between 0 and 1")


def decide_applicability(
    probabilities: Mapping[str, float], *, threshold: float = DEFAULT_DECISION_THRESHOLD
) -> Applicability:
    """Return the highest-probability label at or above threshold, else UNCLEAR.

    Ties use contract label order. Raise ValueError for a threshold outside
    [0, 1], missing or extra classes, or an invalid probability distribution.
    """
    _validate_threshold(threshold)
    if not isinstance(probabilities, Mapping) or set(probabilities) != set(LABELS):
        raise ValueError("Decision requires probabilities for all three applicability labels")
    values = probabilities.values()
    if any(
        isinstance(value, bool) or not isinstance(value, Real) or not 0 <= value <= 1
        for value in values
    ) or not isclose(fsum(values), 1.0, rel_tol=0.0, abs_tol=1e-6):
        raise ValueError("Decision requires finite probabilities between 0 and 1 summing to 1")
    best = max(LABELS, key=probabilities.__getitem__)
    return best if probabilities[best] >= threshold else "UNCLEAR"


def _summarize(values: list[float]) -> dict[str, float]:
    return {"mean": fmean(values), "std": pstdev(values)}


def apply_applicability_decision(
    run_dir: Path,
    output_dir: Path,
    *,
    threshold: float = DEFAULT_DECISION_THRESHOLD,
    model_name: Literal["mlp", "bamibert"] = "mlp",
) -> dict:
    """Score a fixed threshold on the named model's saved training-run predictions.

    Reuse the source pairs, event weights, and seeds. Write final predictions
    and metrics to a new directory and return the metrics. Raise ValueError
    for invalid thresholds or inconsistent artifacts and FileExistsError
    if the destination exists.
    """
    _validate_threshold(threshold)
    threshold = float(threshold)
    run_dir = run_dir.resolve()
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"Decision output already exists: {output_dir}")
    if output_dir.resolve().is_relative_to(run_dir):
        raise ValueError("Decision output must be outside the input run directory")

    source_record_path = run_dir / "record.json"
    record = json.loads(source_record_path.read_bytes())
    if not isinstance(record, dict):
        raise ValueError("Expected a source run record object")
    hashes = verify_file_hashes(
        run_dir, record.get("output_sha256"), ("metrics.json", "predictions.jsonl"), "Source run"
    )
    original = json.loads((run_dir / "metrics.json").read_bytes())
    if not isinstance(original, dict):
        raise ValueError("Expected a source metrics object")
    if original["label_order"] != list(LABELS) or original["weighting"] != "event":
        raise ValueError("Expected source metrics in applicability label order with event weights")
    for key in ("seeds", "label_origin", "evaluation_split"):
        if record.get(key) != original[key]:
            raise ValueError(f"Source run and metrics disagree on {key}")
    split = original["evaluation_split"]
    seeds = original["seeds"]
    reference = {name: model["summary"] for name, model in original["models"].items()}
    if not seeds or len(set(seeds)) != len(seeds) or model_name not in reference:
        raise ValueError(f"Source run requires recorded seeds and {model_name} metrics")

    predictions = {seed: [] for seed in seeds}
    for number, row in enumerate(read_jsonl(run_dir / "predictions.jsonl"), 1):
        if not isinstance(row, dict):
            raise ValueError(f"Source prediction row {number} must be an object")
        if row.get("model") == model_name:
            prediction = _ModelPrediction.model_validate(row)
            if prediction.seed not in predictions:
                raise ValueError(f"{model_name} predictions contain an unrecorded seed")
            predictions[prediction.seed].append(prediction)

    expected_count = original["splits"][split]["pairs"]
    by_seed, output_rows, decided_before = {}, [], []
    expected_pairs = None
    for seed, rows in predictions.items():
        pairs = {
            (row.doc_id, row.event_id, row.profile_id): (row.group_id, row.label) for row in rows
        }
        if not rows or len(rows) != expected_count or len(pairs) != len(rows):
            raise ValueError(f"{model_name} seed {seed} has missing or duplicate validation pairs")
        if expected_pairs is not None and pairs != expected_pairs:
            raise ValueError(f"{model_name} seed {seed} does not use the same pairs and labels")
        expected_pairs = pairs

        gold = [row.label for row in rows]
        raw = [row.predicted_label for row in rows]
        weights = event_weights([(row.doc_id, row.event_id) for row in rows])
        base = compute_metrics(gold, raw, weights)
        if base != original["models"][model_name]["by_seed"][str(seed)]:
            raise ValueError(
                f"{model_name} seed {seed} predictions do not reproduce source metrics"
            )

        final = []
        changes: Counter[str] = Counter()
        for row in rows:
            decision = decide_applicability(row.probabilities, threshold=threshold)
            best = max(LABELS, key=row.probabilities.__getitem__)
            if row.predicted_label != best:
                raise ValueError(
                    f"{model_name} seed {seed} label disagrees with its probability ranking"
                )
            changed = decision != row.predicted_label
            if changed:
                if row.label == "UNCLEAR":
                    changes["corrected_to_unclear"] += 1
                elif row.label == row.predicted_label:
                    changes["overrode_correct_label"] += 1
                else:
                    changes["other"] += 1
            final.append(decision)
            output_rows.append(
                row.model_dump()
                | {
                    "original_predicted_label": row.predicted_label,
                    "predicted_label": decision,
                    "confidence": row.probabilities[best],
                    "changed_to_unclear": changed,
                }
            )
        decided_before.append(sum(label != "UNCLEAR" for label in raw) / len(raw))
        by_seed[str(seed)] = compute_metrics(gold, final, weights) | {
            "decided_rate": sum(label != "UNCLEAR" for label in final) / len(final),
            "changed_labels": changes.total(),
            "decision_changes": dict(changes),
        }

    metrics = {
        "label_order": list(LABELS),
        "label_origin": original["label_origin"],
        "evaluation_split": split,
        "weighting": original["weighting"],
        "seeds": seeds,
        "splits": original["splits"],
        "reference": reference,
        f"{model_name}_fixed_threshold": {
            "threshold": threshold,
            "by_seed": by_seed,
            "summary": {
                name: _summarize([score[name] for score in by_seed.values()])
                for name in ("macro_f1", "applies_recall", "decided_rate")
            },
        },
    }
    reference[model_name]["decided_rate"] = _summarize(decided_before)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".applicability-decision-", dir=output_dir.parent) as temp:
        staging = Path(temp)
        (staging / "metrics.json").write_text(
            json.dumps(metrics, indent=2) + "\n", encoding="utf-8"
        )
        write_jsonl(staging / "predictions.jsonl", output_rows)
        decision_record = {
            "created_at": datetime.now(UTC).isoformat(),
            "dataset_release": record["dataset_release"],
            "profile_set_sha256": record["profile_set_sha256"],
            "source_review": record.get("source_review", {}),
            "evaluation_split": split,
            "label_origin": original["label_origin"],
            "seeds": seeds,
            "model": model_name,
            "threshold": threshold,
            "decision_rule": "Keep the best label at or above threshold, else return UNCLEAR.",
            "threshold_selection": "fixed_input",
            "decided_rate": "Share of predicted labels that are APPLIES or NOT_APPLIES.",
            "source_run": run_dir.name,
            "source_sha256": {"record.json": file_sha256(source_record_path), **hashes},
            "python_version": python_version(),
            "numpy_version": version("numpy"),
            "uv_lock_sha256": file_sha256(Path("uv.lock")) if Path("uv.lock").is_file() else None,
            "code_sha256": {
                path.name: file_sha256(path)
                for path in (Path(__file__), Path(__file__).with_name("applicability_metrics.py"))
            },
            "output_sha256": {
                name: file_sha256(staging / name) for name in ("metrics.json", "predictions.jsonl")
            },
        }
        (staging / "record.json").write_text(
            json.dumps(decision_record, indent=2) + "\n", encoding="utf-8"
        )
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"Decision output already exists: {output_dir}")
        staging.rename(output_dir)
    return metrics
