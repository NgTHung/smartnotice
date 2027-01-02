import json
from pathlib import Path
from runpy import run_path

import pytest

pytest.importorskip("numpy")
pytest.importorskip("sklearn")

import numpy as np  # noqa: E402
from smartnotice.io import file_sha256, write_jsonl  # noqa: E402
from smartnotice.modeling.applicability_metrics import LABELS  # noqa: E402

_TOOL = Path(__file__).resolve().parents[1] / "tools/score_bamibert_ref50.py"
_SCORE = run_path(str(_TOOL))["score_ref50"]


@pytest.fixture
def predictions(tmp_path: Path) -> tuple[Path, list[dict], list[dict]]:
    rows, folds, reference, baseline = [], [], [], []
    for fold in range(5):
        group = f"group-{fold}"
        folds.append({"seed": 42, "group_id": group, "fold": fold})
        for number, label in enumerate(LABELS):
            key = {"doc_id": f"doc-{fold}", "event_id": "e1", "profile_id": f"p{number}"}
            rows.append(key | {"group_id": group, "label": label, "source_type": "email"})
            common = key | {"seed": 42, "fold": fold}
            reference.append(
                common
                | {
                    "group_id": group,
                    "label": label,
                    "predicted_label": label,
                    "probabilities": {name: 0.8 if name == label else 0.1 for name in LABELS},
                }
            )
            wrong = LABELS[(number + 1) % len(LABELS)]
            baseline.append(
                common
                | {
                    "gold_label": label,
                    "predicted_label": wrong,
                    "probabilities": {name: 0.8 if name == wrong else 0.1 for name in LABELS},
                }
            )
    write_jsonl(tmp_path / "sample.jsonl", rows)
    write_jsonl(tmp_path / "folds.jsonl", folds)
    hashes = {name: file_sha256(tmp_path / name) for name in ("sample.jsonl", "folds.jsonl")}
    (tmp_path / "record.json").write_text(json.dumps({"output_sha256": hashes}), encoding="utf-8")
    return tmp_path, reference, baseline


def test_scoring_recovers_metrics_and_group_paired_delta(predictions) -> None:
    snapshot, reference, baseline = predictions
    model_file, baseline_file = snapshot / "bami.jsonl", snapshot / "lgbm.jsonl"
    write_jsonl(model_file, list(reversed(reference)))
    write_jsonl(baseline_file, baseline)
    result = _SCORE(snapshot, model_file, seeds=[42], baseline_path=baseline_file, repeats=200)
    scores = result["seeds"]["42"]
    assert scores["macro_f1"] == pytest.approx(1.0)
    assert scores["applies_recall"] == pytest.approx(1.0)
    assert scores["profile_sensitive_macro_f1"] == pytest.approx(1.0)
    assert scores["nll"] == pytest.approx(-np.log(0.8))
    assert scores["brier"] == pytest.approx(0.06)
    assert scores["ece"] == pytest.approx(0.2)
    assert scores["pair_confusion_matrix"] == [[5, 0, 0], [0, 5, 0], [0, 0, 5]]
    assert result["profile_sensitive_pairs"] == 15
    replay = result["lightgbm_replay"]
    assert replay["seeds"]["42"]["macro_f1"] == 0.0
    delta = replay["bamibert_minus_lightgbm"]["42"]
    assert delta["macro_f1"] == pytest.approx(1.0)
    assert delta["macro_f1_ci95_group_bootstrap"] == pytest.approx([1.0, 1.0])


@pytest.mark.parametrize("fault", ["wrong_fold", "missing_pair", "duplicate_pair"])
def test_scoring_requires_exact_oof_coverage(predictions, fault: str) -> None:
    snapshot, rows, _ = predictions
    if fault == "wrong_fold":
        rows[0]["fold"] = 1
    elif fault == "missing_pair":
        rows.pop()
    else:
        rows.append(rows[0])
    model_file = snapshot / "bami.jsonl"
    write_jsonl(model_file, rows)
    with pytest.raises(ValueError, match="wrong held-out fold|missing 1 OOF|duplicate pair"):
        _SCORE(snapshot, model_file, seeds=[42])
