import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

import pytest
from scipy.sparse import load_npz
from smartnotice.cli import main
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.modeling.applicability_feature_snapshot import build_applicability_features
from smartnotice.modeling.applicability_training import train_applicability
from test_applicability_feature_snapshot import pair_snapshot as pair_snapshot
from test_applicability_snapshot import release as release

_MODELS = {"logreg", "random_forest", "mlp"}
_LABEL_ORDER = ["APPLIES", "NOT_APPLIES", "UNCLEAR"]


@pytest.fixture
def tiny_features(release: Path, pair_snapshot: Path, tmp_path: Path) -> Path:
    output = tmp_path / "features"
    build_applicability_features(release, pair_snapshot, output)
    return output


def test_train_applicability_scores_all_three_models_on_validation(
    tiny_features: Path, tmp_path: Path
) -> None:
    output = tmp_path / "run"
    main(
        [
            "train-applicability",
            "--features",
            str(tiny_features),
            "--output",
            str(output),
            "--seeds",
            "42",
            "43",
        ]
    )

    rows = read_jsonl(tiny_features / "validation" / "rows.jsonl")
    predictions = read_jsonl(output / "predictions.jsonl")
    metrics = json.loads((output / "metrics.json").read_bytes())
    record = json.loads((output / "record.json").read_bytes())
    train = load_npz(tiny_features / "train" / "features.npz").toarray()
    assert record["scaler"]["scale"] == pytest.approx(
        [float(max(abs(column))) or 1.0 for column in train.T]
    )
    assert metrics["evaluation_split"] == "validation"
    assert metrics["label_origin"] == "constraint_rule"
    assert metrics["label_order"] == _LABEL_ORDER
    assert set(metrics["models"]) == _MODELS
    assert len(predictions) == 2 * len(_MODELS) * len(rows)

    event_counts = Counter((row["doc_id"], row["event_id"]) for row in rows)
    for model in _MODELS:
        by_seed = metrics["models"][model]["by_seed"]
        assert set(by_seed) == {"42", "43"}
        for seed in (42, 43):
            model_predictions = [
                row for row in predictions if row["model"] == model and row["seed"] == seed
            ]
            expected_confusion = [[0.0] * len(_LABEL_ORDER) for _ in _LABEL_ORDER]
            for row, pred in zip(rows, model_predictions, strict=True):
                assert {key: pred[key] for key in row} == row
                probabilities = pred["probabilities"]
                assert set(probabilities) == set(_LABEL_ORDER)
                assert all(0.0 <= value <= 1.0 for value in probabilities.values())
                assert sum(probabilities.values()) == pytest.approx(1.0)
                assert probabilities[pred["predicted_label"]] == max(probabilities.values())
                gold = _LABEL_ORDER.index(row["label"])
                guess = _LABEL_ORDER.index(pred["predicted_label"])
                expected_confusion[gold][guess] += 1 / event_counts[row["doc_id"], row["event_id"]]

            scores = by_seed[str(seed)]
            assert scores["n_pairs"] == len(rows)
            assert scores["weight"] == pytest.approx(len(event_counts))
            for actual, expected in zip(
                scores["confusion_matrix"], expected_confusion, strict=True
            ):
                assert actual == pytest.approx(expected)
            assert set(scores["per_class"]) == set(_LABEL_ORDER)


def test_train_applicability_rejects_changed_features(tiny_features: Path, tmp_path: Path) -> None:
    matrix = tiny_features / "train" / "features.npz"
    matrix.write_bytes(matrix.read_bytes() + b"\n")
    output = tmp_path / "run"

    with pytest.raises(ValueError, match=r"(?i)checksum.*features\.npz|features\.npz.*checksum"):
        train_applicability(tiny_features, output, seeds=(42,))
    assert not output.exists()


def test_train_applicability_rejects_groups_shared_by_train_and_validation(
    tiny_features: Path, tmp_path: Path
) -> None:
    train_rows = read_jsonl(tiny_features / "train" / "rows.jsonl")
    validation_rows = tiny_features / "validation" / "rows.jsonl"
    rows = read_jsonl(validation_rows)
    for row in rows:
        row["group_id"] = train_rows[0]["group_id"]
    write_jsonl(validation_rows, rows)

    record_path = tiny_features / "record.json"
    record = json.loads(record_path.read_bytes())
    record["output_sha256"]["validation/rows.jsonl"] = sha256(
        validation_rows.read_bytes()
    ).hexdigest()
    record_path.write_text(json.dumps(record), encoding="utf-8")
    output = tmp_path / "run"

    with pytest.raises(ValueError, match=r"(?i)group"):
        train_applicability(tiny_features, output, seeds=(42,))
    assert not output.exists()
