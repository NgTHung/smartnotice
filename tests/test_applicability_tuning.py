import json
from pathlib import Path

import numpy as np
import pytest
from scipy.sparse import csr_matrix, save_npz
from smartnotice.cli import main
from smartnotice.io import file_sha256, read_jsonl, write_jsonl
from smartnotice.modeling import applicability_tuning
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights


@pytest.fixture
def tuning_features(tmp_path: Path) -> Path:
    root = tmp_path / "features"
    root.mkdir()
    files = ["feature_names.json"]
    columns = ["match_score", "conflict_score", "missing_score"]
    (root / files[0]).write_text(json.dumps(columns), encoding="utf-8")
    splits = {}
    for split, group_count in (("train", 4), ("validation", 2)):
        metadata = []
        values = []
        for doc in range(group_count * 2):
            for index, label in enumerate(LABELS):
                metadata.append(
                    {
                        "doc_id": f"{split}-doc-{doc}",
                        "event_id": "e1",
                        "profile_id": f"p{index}",
                        "group_id": f"{split}-group-{doc // 2}",
                        "label": label,
                    }
                )
                values.append([float(column == index) for column in range(len(columns))])
        row_file = f"{split}/rows.jsonl"
        matrix_file = f"{split}/features.npz"
        write_jsonl(root / row_file, metadata)
        save_npz(root / matrix_file, csr_matrix(np.asarray(values, dtype=np.float32)))
        files.extend((row_file, matrix_file))
        splits[split] = {"rows": len(metadata), "features": len(columns)}
    record = {
        "dataset_release": "synthetic-tuning-fixture",
        "profile_set_sha256": "a" * 64,
        "source_review": {},
        "audience_source": "human",
        "label_origin": "constraint_rule",
        "tfidf": False,
        "source_feature": True,
        "lexicon_sha256": "b" * 64,
        "splits": splits,
        "output_sha256": {name: file_sha256(root / name) for name in files},
    }
    (root / "record.json").write_text(json.dumps(record), encoding="utf-8")
    return root


def test_tuning_uses_only_training_groups_and_scores_selected_model(
    tuning_features: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        applicability_tuning,
        "_MLP_CONFIGS",
        {
            "wider": {"hidden_layer_sizes": (6,), "max_iter": 1},
            "small": {"hidden_layer_sizes": (3,), "learning_rate_init": 0.05, "max_iter": 15},
        },
    )
    output = tmp_path / "tuned"
    main(
        [
            "tune-applicability-mlp",
            "--features",
            str(tuning_features),
            "--output",
            str(output),
            "--seeds",
            "42",
        ]
    )

    train = read_jsonl(tuning_features / "train" / "rows.jsonl")
    validation = read_jsonl(tuning_features / "validation" / "rows.jsonl")
    assignments = read_jsonl(output / "folds.jsonl")
    selection = json.loads((output / "selection.json").read_bytes())
    assert len(assignments) == len({row["group_id"] for row in train})
    assert {row["group_id"] for row in assignments} == {row["group_id"] for row in train}
    assert {row["fold"] for row in assignments} == {0, 1, 2}
    assert selection["selection_split"] == "train"
    assert selection["fold_count"] == 3
    assert set(selection["candidates"]) == {"small", "wider"}
    scores = {name: run["oof_macro_f1"] for name, run in selection["candidates"].items()}
    assert all(0 <= score <= 1 for score in scores.values())
    assert scores["small"] > scores["wider"]
    assert scores[selection["selected"]] == max(scores.values())

    predictions = read_jsonl(output / "predictions.jsonl")
    metrics = json.loads((output / "metrics.json").read_bytes())
    provenance = json.loads((output / "record.json").read_bytes())
    assert metrics["evaluation_split"] == "validation"
    assert metrics["label_order"] == list(LABELS)
    assert metrics["seeds"] == [42]
    assert set(metrics["models"]) == {"mlp"}
    for source, prediction in zip(validation, predictions, strict=True):
        assert {key: prediction[key] for key in source} == source
        assert (prediction["model"], prediction["seed"]) == ("mlp", 42)
        assert set(prediction["probabilities"]) == set(LABELS)
        assert sum(prediction["probabilities"].values()) == pytest.approx(1.0)
    weights = event_weights([(row["doc_id"], row["event_id"]) for row in validation])
    assert metrics["models"]["mlp"]["by_seed"]["42"] == compute_metrics(
        [row["label"] for row in validation],
        [row["predicted_label"] for row in predictions],
        weights,
    )
    assert provenance["output_sha256"]["selection.json"] == file_sha256(output / "selection.json")


def test_tuning_rejects_insufficient_training_groups(tuning_features: Path, tmp_path: Path) -> None:
    rows_file = tuning_features / "train" / "rows.jsonl"
    rows = read_jsonl(rows_file)
    for row in rows:
        row["group_id"] = "train-single-group"
    write_jsonl(rows_file, rows)
    record_path = tuning_features / "record.json"
    record = json.loads(record_path.read_bytes())
    record["output_sha256"]["train/rows.jsonl"] = file_sha256(rows_file)
    record_path.write_text(json.dumps(record), encoding="utf-8")
    output = tmp_path / "tuned"

    with pytest.raises(ValueError, match=r"(?i)group"):
        applicability_tuning.tune_applicability_mlp(tuning_features, output, seeds=(42,))
    assert not output.exists()
