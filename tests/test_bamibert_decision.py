import pytest

pytest.importorskip("numpy")

import numpy as np  # noqa: E402
from smartnotice.modeling.bamibert_decision import (  # noqa: E402
    choose_threshold,
    fit_temperature,
    selective_metrics,
    temperature_nll,
)


def test_threshold_uses_raw_argmax_and_keeps_ties_in_one_operating_point():
    probs = np.array([[0.9, 0.05, 0.05], [0.1, 0.8, 0.1], [0.8, 0.1, 0.1], [0.02, 0.03, 0.95]])
    gold = np.array([0, 1, 1, 2])
    tau, curve = choose_threshold(probs, gold, 0.05)
    assert tau == 0.9
    assert curve[0]["coverage"] == 0.75
    assert curve[0]["risk"] == pytest.approx(1 / 3)
    assert curve[-1]["risk"] is None
    selected = selective_metrics(probs, gold, ["a", "a", "b", "b"], tau, repeats=40)
    assert selected["answered"] == 1
    assert selected["coverage"] == 0.25
    assert selected["risk"] == 0
    assert selected["bootstrap"]["risk_p95"] == 0


def test_temperature_reduces_nll_on_overconfident_logits():
    logits = np.array([[10.0, 0, 0], [8.0, 0, 0], [0, 0, 5]])
    gold = np.array([0, 1, 2])
    t, nll = fit_temperature(logits, gold)
    assert 1 < t <= 20
    assert nll < temperature_nll(logits, gold, 1)
