import json
from pathlib import Path

import pytest
from smartnotice.cli import main
from smartnotice.io import file_sha256, read_jsonl, write_jsonl
from smartnotice.modeling.applicability_decision import (
    apply_applicability_decision,
    decide_applicability,
)
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights


@pytest.fixture
def saved_run(tmp_path: Path) -> Path:
    run = tmp_path / "training"
    cases = [
        ("d1", "p1", "APPLIES", "APPLIES", (0.60, 0.25, 0.15)),
        ("d1", "p2", "UNCLEAR", "NOT_APPLIES", (0.15, 0.55, 0.30)),
        ("d2", "p1", "NOT_APPLIES", "NOT_APPLIES", (0.12, 0.78, 0.10)),
        ("d3", "p1", "UNCLEAR", "UNCLEAR", (0.22, 0.23, 0.55)),
    ]
    rows = [
        {
            "doc_id": doc_id,
            "event_id": "e1",
            "profile_id": profile_id,
            "group_id": doc_id,
            "label": gold,
            "predicted_label": predicted,
            "probabilities": dict(zip(LABELS, probabilities, strict=True)),
            "model": model,
            "seed": 42,
        }
        for model in ("logreg", "random_forest", "mlp")
        for doc_id, profile_id, gold, predicted, probabilities in cases
    ]
    write_jsonl(run / "predictions.jsonl", rows)
    baseline = compute_metrics(
        [case[2] for case in cases],
        [case[3] for case in cases],
        event_weights([(case[0], "e1") for case in cases]),
    )
    metrics = {
        "label_origin": "constraint_rule",
        "label_order": list(LABELS),
        "evaluation_split": "validation",
        "weighting": "event",
        "seeds": [42],
        "splits": {"validation": {"documents": 3, "groups": 3, "events": 3, "pairs": 4}},
        "models": {
            model: {
                "by_seed": {"42": baseline},
                "summary": {
                    metric: {"mean": baseline[metric], "std": 0.0}
                    for metric in ("macro_f1", "applies_recall")
                },
            }
            for model in ("logreg", "random_forest", "mlp")
        },
    }
    (run / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    record = {
        "dataset_release": "synthetic-decision-fixture",
        "profile_set_sha256": "a" * 64,
        "source_review": {},
        "audience_source": "human",
        "label_origin": "constraint_rule",
        "evaluation_split": "validation",
        "weighting": "event",
        "seeds": [42],
        "splits": metrics["splits"],
        "output_sha256": {
            name: file_sha256(run / name) for name in ("metrics.json", "predictions.jsonl")
        },
    }
    (run / "record.json").write_text(json.dumps(record), encoding="utf-8")
    return run


def test_decision_keeps_exact_threshold_and_abstains_below() -> None:
    probabilities = {"APPLIES": 0.60, "NOT_APPLIES": 0.25, "UNCLEAR": 0.15}
    assert decide_applicability(probabilities) == "APPLIES"
    assert decide_applicability(probabilities, threshold=0.61) == "UNCLEAR"
    tied = {"NOT_APPLIES": 0.5, "UNCLEAR": 0.0, "APPLIES": 0.5}
    assert decide_applicability(tied, threshold=0.5) == "APPLIES"


@pytest.mark.parametrize(
    "probabilities",
    [
        {"APPLIES": 0.60, "NOT_APPLIES": 0.25},
        {"APPLIES": 0.60, "NOT_APPLIES": 0.25, "UNCLEAR": 0.30},
        {"APPLIES": 0.60, "NOT_APPLIES": -0.10, "UNCLEAR": 0.50},
        {"APPLIES": 0.60, "NOT_APPLIES": float("nan"), "UNCLEAR": 0.40},
    ],
)
def test_decision_rejects_invalid_probabilities(probabilities: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        decide_applicability(probabilities)


@pytest.mark.parametrize("threshold", [-0.01, 1.01, float("nan")])
def test_decision_rejects_invalid_threshold(threshold: float) -> None:
    probabilities = {"APPLIES": 0.60, "NOT_APPLIES": 0.25, "UNCLEAR": 0.15}
    with pytest.raises(ValueError):
        decide_applicability(probabilities, threshold=threshold)


def test_cli_applies_decision_to_saved_mlp_predictions(saved_run: Path, tmp_path: Path) -> None:
    output = tmp_path / "decision"
    source_hash = file_sha256(saved_run / "predictions.jsonl")
    main(["apply-applicability-decision", "--run", str(saved_run), "--output", str(output)])

    raw = [row for row in read_jsonl(saved_run / "predictions.jsonl") if row["model"] == "mlp"]
    predictions = read_jsonl(output / "predictions.jsonl")
    assert predictions == [
        row
        | {
            "original_predicted_label": row["predicted_label"],
            "predicted_label": label,
            "confidence": max(row["probabilities"].values()),
            "changed_to_unclear": row["predicted_label"] != label,
        }
        for row, label in zip(raw, ("APPLIES", "UNCLEAR", "NOT_APPLIES", "UNCLEAR"), strict=True)
    ]
    assert file_sha256(saved_run / "predictions.jsonl") == source_hash

    metrics = json.loads((output / "metrics.json").read_bytes())
    decision = metrics["mlp_fixed_threshold"]
    assert decision["threshold"] == 0.60
    assert decision["by_seed"]["42"]["n_pairs"] == 4
    assert decision["by_seed"]["42"]["weight"] == 3.0
    assert decision["by_seed"]["42"]["confusion_matrix"] == [
        [0.5, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.5],
    ]
    assert decision["summary"]["macro_f1"]["mean"] == 1.0
    assert metrics["reference"]["mlp"]["macro_f1"]["mean"] == pytest.approx(13 / 15)

    record = json.loads((output / "record.json").read_bytes())
    for name in ("metrics.json", "predictions.jsonl"):
        assert record["output_sha256"][name] == file_sha256(output / name)


def test_decision_rejects_changed_predictions(saved_run: Path, tmp_path: Path) -> None:
    predictions = saved_run / "predictions.jsonl"
    predictions.write_bytes(predictions.read_bytes() + b"\n")
    output = tmp_path / "decision"

    with pytest.raises(ValueError, match=r"(?i)checksum.*predictions\.jsonl"):
        apply_applicability_decision(saved_run, output)
    assert not output.exists()
