"""Score three-class applicability with the weighted confusion from PR #23."""

from collections import Counter
from collections.abc import Sequence
from typing import get_args

import numpy as np
from smartnotice.schemas import Applicability

LABELS = get_args(Applicability)
_LABEL_INDEX = {label: index for index, label in enumerate(LABELS)}


def event_weights(keys: Sequence[tuple[str, str]]) -> np.ndarray:
    """Return pair weights in input order that sum to one per document/event key."""
    counts = Counter(keys)
    return np.array([1 / counts[key] for key in keys], dtype=float)


def compute_metrics(
    gold: Sequence[str] | np.ndarray,
    pred: Sequence[str] | np.ndarray,
    weights: Sequence[float] | np.ndarray,
) -> dict:
    """Score predictions in contract label order and give absent classes zero scores.

    The confusion matrix has gold rows and predicted columns. Supports and total
    weight use the supplied weights. The pair count is unweighted. Raise
    ValueError for mismatched lengths, unknown labels, or invalid weights.
    """
    pair_weights = np.asarray(weights, dtype=float)
    if pair_weights.ndim != 1:
        raise ValueError("Metric weights must be a one-dimensional sequence")
    if len(gold) != len(pred) or len(gold) != len(pair_weights):
        raise ValueError("Gold labels, predictions, and weights must have equal lengths")
    if not np.isfinite(pair_weights).all() or (pair_weights < 0).any():
        raise ValueError("Metric weights must be finite and nonnegative")
    try:
        gold_ids = np.array([_LABEL_INDEX[label] for label in gold], dtype=np.intp)
        pred_ids = np.array([_LABEL_INDEX[label] for label in pred], dtype=np.intp)
    except KeyError:
        raise ValueError("Metrics require labels from the applicability contract") from None

    size = len(LABELS)
    bins = np.bincount(size * gold_ids + pred_ids, weights=pair_weights, minlength=size**2)
    matrix = bins.reshape(size, size)
    gold_support = matrix.sum(axis=1)
    predicted_support = matrix.sum(axis=0)
    correct = matrix.diagonal()
    precision = np.divide(
        correct, predicted_support, out=np.zeros(size), where=predicted_support > 0
    )
    recall = np.divide(correct, gold_support, out=np.zeros(size), where=gold_support > 0)
    support_sum = gold_support + predicted_support
    f1 = np.divide(2 * correct, support_sum, out=np.zeros(size), where=support_sum > 0)
    return {
        "n_pairs": len(gold),
        "weight": float(gold_support.sum()),
        "macro_f1": float(f1.mean()),
        "applies_recall": float(recall[_LABEL_INDEX["APPLIES"]]),
        "confusion_matrix": matrix.tolist(),
        "per_class": {
            label: {
                "precision": float(precision[index]),
                "recall": float(recall[index]),
                "f1": float(f1[index]),
                "support": float(gold_support[index]),
                "predicted_support": float(predicted_support[index]),
            }
            for index, label in enumerate(LABELS)
        },
    }
