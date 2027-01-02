"""Score complete ref50 out-of-fold predictions for the applicability report."""

import argparse
import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from smartnotice.io import file_sha256, read_jsonl, verify_file_hashes
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights
from smartnotice.preprocessing.split import DEFAULT_SEED

_PAIR_KEY = ("doc_id", "event_id", "profile_id")
_LABEL_IDS = {label: index for index, label in enumerate(LABELS)}
_TABLE_FIELDS = ("macro_f1", "applies_recall", "profile_sensitive_macro_f1", "nll", "brier", "ece")
_REPORT_LIGHTGBM = (0.889, 0.929, 0.757, 0.312, 0.156, 0.041)
_CLASSES = np.array(LABELS)
_BINS = 10


def _read_object(path: Path) -> dict:
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError(f"{path.name}: expected a JSON object")
    return record


def _index_predictions(
    path: Path,
    sample: list[dict],
    folds: dict[int, dict[str, int]],
    *,
    historical_lightgbm: bool = False,
) -> dict[int, np.ndarray]:
    indices = {tuple(row[field] for field in _PAIR_KEY): i for i, row in enumerate(sample)}
    if len(indices) != len(sample):
        raise ValueError("Reference sample contains duplicate pair IDs")
    shape = (len(sample), len(LABELS))
    predictions = {seed: np.full(shape, np.nan) for seed in folds}
    with path.open(encoding="utf-8-sig") as stream:
        for line, raw in enumerate(stream, 1):
            try:
                row = json.loads(raw)
                seed = row["seed"]
                index = indices[tuple(row[field] for field in _PAIR_KEY)]
                reference = sample[index]
                group = reference["group_id"]
                if row["fold"] != folds[seed][group]:
                    raise ValueError("prediction is in the wrong held-out fold")
                if not historical_lightgbm and row["group_id"] != group:
                    raise ValueError("prediction has the wrong document group")
                label_field = "gold_label" if historical_lightgbm else "label"
                if row[label_field] != reference["label"]:
                    raise ValueError("prediction has the wrong reference label")
                if not np.isnan(predictions[seed][index, 0]):
                    raise ValueError("duplicate pair for the seed")
                probabilities = row["probabilities"]
                if probabilities.keys() != _LABEL_IDS.keys():
                    raise ValueError("probabilities must cover all three classes")
                values = np.array([probabilities[label] for label in LABELS], dtype=float)
                if (
                    not np.isfinite(values).all()
                    or (values < 0).any()
                    or (values > 1).any()
                    or not np.isclose(values.sum(), 1, atol=1e-6, rtol=0)
                ):
                    raise ValueError("probabilities must be finite, nonnegative, and sum to one")
                if row["predicted_label"] != LABELS[values.argmax()]:
                    raise ValueError("predicted label disagrees with probability argmax")
                predictions[seed][index] = values
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{path.name}:{line}: invalid OOF row ({exc})") from exc
    for seed, values in predictions.items():
        missing = np.isnan(values[:, 0]).sum()
        if missing:
            raise ValueError(f"{path.name}: seed {seed} is missing {missing} OOF predictions")
    return predictions


def _fold_maps(
    rows: list[dict], seeds: Sequence[int], groups: set[str]
) -> dict[int, dict[str, int]]:
    folds: dict[int, dict[str, int]] = {seed: {} for seed in seeds}
    for row in rows:
        seed, group, fold = row["seed"], row["group_id"], row["fold"]
        if seed not in folds:
            continue
        if group in folds[seed]:
            raise ValueError(f"Reference folds repeat group {group} for seed {seed}")
        folds[seed][group] = fold
    for seed, mapping in folds.items():
        if mapping.keys() != groups or set(mapping.values()) != set(range(5)):
            raise ValueError(f"Seed {seed} must assign every sample group to one of five folds")
    return folds


def _calibration(gold: np.ndarray, probs: np.ndarray) -> dict:
    correct = probs.argmax(axis=1) == gold
    confidence = probs.max(axis=1)
    indices = np.minimum((confidence * _BINS).astype(int), _BINS - 1)
    counts = np.bincount(indices, minlength=_BINS)
    correct_sums = np.bincount(indices, weights=correct, minlength=_BINS)
    confidence_sums = np.bincount(indices, weights=confidence, minlength=_BINS)
    bins = [
        {
            "bin": i,
            "count": int(count),
            "accuracy": float(correct_sums[i] / count),
            "mean_confidence": float(confidence_sums[i] / count),
        }
        for i, count in enumerate(counts)
        if count
    ]
    assigned = probs[np.arange(len(gold)), gold]
    return {
        "accuracy": float(correct.mean()),
        "nll": float(-np.log(assigned.clip(min=np.finfo(float).eps)).mean()),
        "brier": float(np.square(probs - np.eye(len(LABELS))[gold]).sum(axis=1).mean()),
        "ece": float(np.abs(correct_sums - confidence_sums).sum() / len(gold)),
        "ece_bins": bins,
    }


def _group_confusion(
    gold: np.ndarray, guesses: np.ndarray, groups: np.ndarray, weights: np.ndarray
) -> np.ndarray:
    size = len(LABELS)
    cells = groups * size**2 + gold * size + guesses
    return np.bincount(cells, weights=weights, minlength=(groups.max() + 1) * size**2).reshape(
        -1, size, size
    )


def _bootstrap_scores(group_confusion: np.ndarray, draws: np.ndarray) -> np.ndarray:
    matrix = group_confusion[draws].sum(axis=1)
    support = matrix.sum(axis=1) + matrix.sum(axis=2)
    correct = np.diagonal(matrix, axis1=1, axis2=2)
    return np.divide(2 * correct, support, out=np.zeros_like(support), where=support > 0).mean(
        axis=1
    )


def _ci(values: np.ndarray) -> list[float]:
    return np.percentile(values, [2.5, 97.5]).tolist()


def _score(
    gold: np.ndarray,
    probs: np.ndarray,
    weights: np.ndarray,
    groups: np.ndarray,
    draws: np.ndarray,
    sensitive: np.ndarray,
    sources: np.ndarray,
) -> tuple[dict, np.ndarray]:
    guesses = probs.argmax(axis=1)
    reference, predicted = _CLASSES[gold], _CLASSES[guesses]
    score = compute_metrics(reference, predicted, weights)
    sensitive_score = compute_metrics(
        reference[sensitive], predicted[sensitive], weights[sensitive]
    )
    bootstrap = _bootstrap_scores(_group_confusion(gold, guesses, groups, weights), draws)
    size = len(LABELS)
    by_source = {}
    for source in sorted(set(sources)):
        mask = sources == source
        by_source[source] = compute_metrics(reference[mask], predicted[mask], weights[mask])
    return score | _calibration(gold, probs) | {
        "pair_confusion_matrix": np.bincount(gold * size + guesses, minlength=size**2)
        .reshape(size, size)
        .tolist(),
        "profile_sensitive_macro_f1": sensitive_score["macro_f1"],
        "profile_sensitive": sensitive_score,
        "macro_f1_ci95_group_bootstrap": _ci(bootstrap),
        "by_source": by_source,
    }, bootstrap


def _summarize(seeds: dict[str, dict]) -> dict:
    return {
        name: {
            "mean": float(np.mean([seed[name] for seed in seeds.values()])),
            "population_std": float(np.std([seed[name] for seed in seeds.values()])),
        }
        for name in (*_TABLE_FIELDS, "accuracy")
    }


def _training_measurements(record: dict, seeds: Sequence[int]) -> dict:
    fits = [fit for seed in seeds for fit in record["fits"][str(seed)]]
    losses = np.array([fit["epoch_losses"] for fit in fits])
    expected = {(seed, fold) for seed in seeds for fold in range(5)}
    if len(fits) != len(expected) or {(fit["seed"], fit["fold"]) for fit in fits} != expected:
        raise ValueError("Training measurements must cover every scored seed and fold")
    if losses.ndim != 2 or not losses.shape[1] or not np.isfinite(losses).all():
        raise ValueError("Training measurements must contain complete finite losses per epoch")
    return {
        "trainable_parameters": fits[0]["trainable_parameters"],
        "total_parameters": fits[0]["total_parameters"],
        "fit_seconds": sum(fit["fit_seconds"] for fit in fits),
        "predict_seconds": sum(fit["predict_seconds"] for fit in fits),
        "peak_cuda_memory_bytes": max(
            (
                fit["peak_cuda_memory_bytes"]
                for fit in fits
                if fit["peak_cuda_memory_bytes"] is not None
            ),
            default=None,
        ),
        "epoch_mean_loss": losses.mean(axis=0).tolist(),
        "epoch_population_std_loss": losses.std(axis=0).tolist(),
        "fold_count": len(fits),
        "folds": fits,
    }


def _plot_training(training: dict, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    mean = np.array(training["epoch_mean_loss"])
    std = np.array(training["epoch_population_std_loss"])
    epochs = np.arange(1, len(mean) + 1)
    figure, axis = plt.subplots(figsize=(6, 2.4), layout="constrained")
    axis.plot(epochs, mean, marker="o", color="#17617c", label="Trung bình")
    axis.fill_between(
        epochs,
        mean - std,
        mean + std,
        linewidth=0,
        color="#17617c",
        alpha=0.22,
        label="± 1 độ lệch chuẩn",
    )
    axis.set(xlabel="Epoch", ylabel="Hàm mất mát huấn luyện", xticks=epochs)
    axis.grid(axis="y", alpha=0.25)
    axis.legend(frameon=False, loc="best")
    figure.savefig(path)
    plt.close(figure)


def score_ref50(
    snapshot: Path,
    predictions_path: Path,
    *,
    seeds: Sequence[int],
    baseline_path: Path | None = None,
    repeats: int = 2000,
) -> dict:
    """Return ref50 metrics for complete seeds and an optional aligned LightGBM replay.

    Calibration weights pairs equally. Classification weights each event equally.
    Percentile intervals use paired random draws of entire document groups.
    Raise ValueError for incomplete, mismatched, or duplicated predictions.
    """
    if not seeds or len(set(seeds)) != len(seeds) or repeats < 1:
        raise ValueError("Provide distinct seeds and a positive number of bootstrap replicates")
    manifest = _read_object(snapshot / "record.json")
    hashes = verify_file_hashes(
        snapshot, manifest["output_sha256"], ("sample.jsonl", "folds.jsonl"), "ref50"
    )
    sample = read_jsonl(snapshot / "sample.jsonl")
    if not sample:
        raise ValueError("The ref50 sample is empty")
    group_names = sorted({row["group_id"] for row in sample})
    fold_map = _fold_maps(read_jsonl(snapshot / "folds.jsonl"), seeds, set(group_names))
    predictions = _index_predictions(predictions_path, sample, fold_map)
    baseline = (
        _index_predictions(baseline_path, sample, fold_map, historical_lightgbm=True)
        if baseline_path is not None
        else None
    )

    event_keys = [(row["doc_id"], row["event_id"]) for row in sample]
    group_index = {group: i for i, group in enumerate(group_names)}
    groups = np.array([group_index[row["group_id"]] for row in sample])
    sources = np.array([row["source_type"] for row in sample])
    gold = np.array([_LABEL_IDS[row["label"]] for row in sample])
    labels_by_event: dict[tuple[str, str], set[int]] = defaultdict(set)
    for event, label in zip(event_keys, gold, strict=True):
        labels_by_event[event].add(int(label))
    sensitive_events = {event for event, labels in labels_by_event.items() if len(labels) > 1}
    sensitive = np.array([event in sensitive_events for event in event_keys])
    weights = event_weights(event_keys)
    draws = np.random.default_rng(DEFAULT_SEED).integers(
        len(group_names), size=(repeats, len(group_names))
    )

    scored, scored_baseline, deltas = {}, {}, {}
    for seed, probs in predictions.items():
        scored[str(seed)], bami_bootstrap = _score(
            gold, probs, weights, groups, draws, sensitive, sources
        )
        if baseline is not None:
            replay, replay_bootstrap = _score(
                gold, baseline[seed], weights, groups, draws, sensitive, sources
            )
            scored_baseline[str(seed)] = replay
            deltas[str(seed)] = {
                name: scored[str(seed)][name] - replay[name] for name in _TABLE_FIELDS
            } | {"macro_f1_ci95_group_bootstrap": _ci(bami_bootstrap - replay_bootstrap)}

    report = {
        "label_origin": "constraint_rule",
        "label_order": list(LABELS),
        "sample_pairs": len(sample),
        "sample_events": len(labels_by_event),
        "sample_groups": len(group_names),
        "profile_sensitive_pairs": int(sensitive.sum()),
        "profile_sensitive_events": len(sensitive_events),
        "bootstrap": {"unit": "group_id", "seed": DEFAULT_SEED, "replicates": repeats},
        "classification_weighting": "event",
        "calibration_weighting": "pair",
        "input_sha256": hashes | {"oof_predictions.jsonl": file_sha256(predictions_path)},
        "seeds": scored,
        "summary": _summarize(scored),
    }
    if baseline_path is not None:
        exact_to_report = (
            tuple(round(scored_baseline["42"][name], 3) for name in _TABLE_FIELDS)
            == _REPORT_LIGHTGBM
            if "42" in scored_baseline
            else None
        )
        report["lightgbm_replay"] = {
            "oof_predictions_sha256": file_sha256(baseline_path),
            "matches_report_table20_at_three_decimals": exact_to_report,
            "seeds": scored_baseline,
            "summary": _summarize(scored_baseline),
            "bamibert_minus_lightgbm": deltas,
        }
    return report


def main() -> None:
    """Write report metrics only after all requested prediction joins validate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--lightgbm", type=Path, help="OOF prediction file from the CPU replay")
    parser.add_argument(
        "--training-figure", type=Path, help="PDF path for the mean train-loss curve"
    )
    parser.add_argument("--seeds", type=int, nargs="+", default=(42, 43, 44))
    args = parser.parse_args()
    record = _read_object(args.run / "record.json")
    verify_file_hashes(
        args.run, record["output_sha256"], ("oof_predictions.jsonl",), "BamiBERT training"
    )
    metrics = score_ref50(
        args.snapshot,
        args.run / "oof_predictions.jsonl",
        seeds=args.seeds,
        baseline_path=args.lightgbm,
    )
    metrics["training"] = _training_measurements(record, args.seeds)
    metrics["input_sha256"]["run_record.json"] = file_sha256(args.run / "record.json")
    metrics["scoring_code_sha256"] = file_sha256(Path(__file__))
    if args.training_figure is not None:
        _plot_training(metrics["training"], args.training_figure)
    (args.run / "report_metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
