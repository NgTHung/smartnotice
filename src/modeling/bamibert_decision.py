"""Fit temperature and a group-validated decision threshold on development data."""

import numpy as np
from scipy.special import logsumexp, softmax
from smartnotice.modeling.applicability_metrics import LABELS
from smartnotice.preprocessing.split import DEFAULT_SEED

_UNCLEAR = LABELS.index("UNCLEAR")


def temperature_nll(logits: np.ndarray, labels: np.ndarray, temperature: float) -> float:
    """Return mean multiclass negative log likelihood at a positive temperature."""
    scaled = logits.astype(np.float64) / temperature
    return float((logsumexp(scaled, axis=1) - scaled[np.arange(len(labels)), labels]).mean())


def fit_temperature(logits: np.ndarray, labels: np.ndarray) -> tuple[float, float]:
    """Choose a temperature using 1,001 log-spaced points from 0.05 through 20."""
    grid = np.geomspace(0.05, 20.0, 1001)
    scores = [temperature_nll(logits, labels, value) for value in grid]
    selected = int(np.argmin(scores))
    return float(grid[selected]), scores[selected]


def temperature_probabilities(logits: np.ndarray, temperature: float) -> np.ndarray:
    """Return multiclass probabilities after dividing the logits by temperature."""
    return softmax(logits.astype(np.float64) / temperature, axis=1)


def selective_metrics(
    probs: np.ndarray, labels: np.ndarray, groups: list[str], tau: float, *, repeats: int = 2000
) -> dict:
    """Evaluate raw-probability coverage and risk with a document-group bootstrap."""
    predicted = probs.argmax(axis=1)
    accepted = (predicted != _UNCLEAR) & (probs.max(axis=1) >= tau)
    errors = accepted & (predicted != labels)
    _, ids = np.unique(groups, return_inverse=True)
    counts = np.bincount(ids)
    answered = np.bincount(ids, weights=accepted)
    wrong = np.bincount(ids, weights=errors)
    draws = np.random.default_rng(DEFAULT_SEED).integers(len(counts), size=(repeats, len(counts)))
    bootstrap_answered = answered[draws].sum(axis=1)
    bootstrap_wrong = wrong[draws].sum(axis=1)
    coverage = bootstrap_answered / counts[draws].sum(axis=1)
    nonempty = bootstrap_answered > 0
    risks = bootstrap_wrong[nonempty] / bootstrap_answered[nonempty]
    return {
        "pairs": len(labels),
        "groups": len(counts),
        "answered": int(accepted.sum()),
        "errors": int(errors.sum()),
        "coverage": float(accepted.mean()),
        "risk": float(errors.sum() / accepted.sum()) if accepted.any() else None,
        "bootstrap": {
            "seed": DEFAULT_SEED,
            "replicates": repeats,
            "nonempty_risk_replicates": int(nonempty.sum()),
            "risk_p05": float(np.percentile(risks, 5)) if len(risks) else None,
            "risk_p95": float(np.percentile(risks, 95)) if len(risks) else None,
            "coverage_p05": float(np.percentile(coverage, 5)),
            "coverage_p95": float(np.percentile(coverage, 95)),
        },
    }


def choose_threshold(
    probs: np.ndarray, labels: np.ndarray, risk_limit: float
) -> tuple[float, list]:
    """Choose the smallest observed confidence with positive coverage and acceptable risk."""
    confidence = probs.max(axis=1)
    predicted = probs.argmax(axis=1)
    order = np.argsort(confidence)
    distinct, first = np.unique(confidence[order], return_index=True)
    answered = predicted[order] != _UNCLEAR
    wrong = answered & (predicted[order] != labels[order])
    counts = np.cumsum(answered[::-1])[::-1][first]
    errors = np.cumsum(wrong[::-1])[::-1][first]
    curve = [
        {
            "tau": float(tau),
            "coverage": int(count) / len(labels),
            "risk": int(error) / int(count) if count else None,
        }
        for tau, count, error in zip(distinct, counts, errors, strict=True)
    ]
    for row in curve:
        if row["risk"] is not None and row["risk"] <= risk_limit:
            return row["tau"], curve
    raise ValueError("No confidence threshold reaches the risk target with positive coverage")
