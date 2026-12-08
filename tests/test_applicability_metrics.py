import pytest
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights


def test_metrics_count_each_document_event_once():
    keys = [("d1", "e1"), ("d1", "e1"), ("d1", "e2"), ("d2", "e1")]
    weights = event_weights(keys)
    assert weights.tolist() == [0.5, 0.5, 1.0, 1.0]

    metrics = compute_metrics(
        ["APPLIES", "APPLIES", "NOT_APPLIES", "UNCLEAR"],
        ["APPLIES", "NOT_APPLIES", "NOT_APPLIES", "APPLIES"],
        weights,
    )
    assert metrics["n_pairs"] == 4
    assert metrics["weight"] == 3
    assert list(metrics["per_class"]) == list(LABELS) == ["APPLIES", "NOT_APPLIES", "UNCLEAR"]
    assert metrics["confusion_matrix"] == [[0.5, 0.5, 0], [0, 1, 0], [1, 0, 0]]
    assert metrics["macro_f1"] == pytest.approx(0.4)
    assert metrics["applies_recall"] == pytest.approx(0.5)
    assert metrics["per_class"]["APPLIES"] == pytest.approx(
        {"precision": 1 / 3, "recall": 0.5, "f1": 0.4, "support": 1, "predicted_support": 1.5}
    )


def test_metrics_keep_missing_classes_in_macro_average():
    metrics = compute_metrics(["APPLIES"], ["APPLIES"], [1])
    assert metrics["macro_f1"] == pytest.approx(1 / 3)
    assert metrics["per_class"]["UNCLEAR"] == {
        "precision": 0,
        "recall": 0,
        "f1": 0,
        "support": 0,
        "predicted_support": 0,
    }


@pytest.mark.parametrize("weight", [float("nan"), float("inf"), -1.0])
def test_metrics_reject_invalid_weights(weight):
    with pytest.raises(ValueError, match="finite and nonnegative"):
        compute_metrics(["APPLIES"], ["APPLIES"], [weight])


def test_metrics_reject_unknown_labels_and_mismatched_lengths():
    with pytest.raises(ValueError, match="applicability contract"):
        compute_metrics(["APPLIES"], ["UNKNOWN"], [1])
    with pytest.raises(ValueError, match="equal lengths"):
        compute_metrics(["APPLIES"], ["APPLIES"], [])
