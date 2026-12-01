import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from scipy import sparse
from smartnotice.cli import main
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.applicability_snapshot import freeze_applicability_data
from smartnotice.modeling.applicability_feature_snapshot import build_applicability_features
from test_applicability_snapshot import _write_checksums
from test_applicability_snapshot import release as release


@pytest.fixture
def pair_snapshot(release: Path, tmp_path: Path) -> Path:
    assignments_path = release / "assignments.jsonl"
    assignments = read_jsonl(assignments_path)
    for assignment in assignments:
        assignment["group_id"] = f"frozen-{assignment['group_id']}"
    write_jsonl(assignments_path, assignments)
    _write_checksums(release)
    output = tmp_path / "pairs"
    freeze_applicability_data(release, output, profile_count=3, seed=7)
    return output


def test_feature_export_aligns_pairs_and_reuses_structured_columns(
    release: Path, pair_snapshot: Path, tmp_path: Path
) -> None:
    output = tmp_path / "features"
    main(
        [
            "build-applicability-features",
            "--split-dir",
            str(release),
            "--snapshot",
            str(pair_snapshot),
            "--output",
            str(output),
        ]
    )

    names = json.loads((output / "feature_names.json").read_bytes())
    record = json.loads((output / "record.json").read_bytes())
    assignments = {
        row["doc_id"]: row["group_id"] for row in read_jsonl(pair_snapshot / "assignments.jsonl")
    }
    profiles = {
        row["profile_id"]: row["cohort"] for row in read_jsonl(pair_snapshot / "profiles.jsonl")
    }
    assert len(set(names)) == len(names)
    assert not {"label", "label_origin", "rule_reason", "doc_id", "event_id", "profile_id"} & set(
        names
    )
    assert all(not name.startswith("tfidf:") for name in names)
    assert record["audience_source"] == "human"
    assert record["tfidf"] is False
    assert record["source_feature"] is True
    assert set(record["splits"]) == {"train", "validation"}
    assert set(record["output_sha256"]) == {
        "feature_names.json",
        "train/features.npz",
        "train/rows.jsonl",
        "validation/features.npz",
        "validation/rows.jsonl",
    }
    for name, digest in record["output_sha256"].items():
        assert sha256((output / name).read_bytes()).hexdigest() == digest

    for split, cohort in (("train", 2024), ("validation", 2099)):
        pairs = read_jsonl(pair_snapshot / split / "pairs.jsonl")
        rows = read_jsonl(output / split / "rows.jsonl")
        features = sparse.load_npz(output / split / "features.npz")
        assert rows == [
            {
                "doc_id": pair["doc_id"],
                "event_id": pair["event_id"],
                "profile_id": pair["profile_id"],
                "group_id": assignments[pair["doc_id"]],
                "label": pair["label"],
            }
            for pair in pairs
        ]
        assert features.format == "csr"
        assert features.shape == (len(rows), len(names))
        assert record["splits"][split]["rows"] == len(rows)
        assert record["splits"][split]["features"] == len(names)
        assert np.isfinite(features.data).all()
        audience_column = features[:, names.index("n_audience")].toarray().ravel()
        match_column = features[:, names.index("cohort_match")].toarray().ravel()
        assert audience_column.tolist() == [int(row["event_id"] == "e1") for row in rows]
        assert match_column.tolist() == [
            int(row["event_id"] == "e1" and profiles[row["profile_id"]] == cohort) for row in rows
        ]


@pytest.mark.parametrize(
    ("root_name", "filename"),
    [
        ("snapshot", "pairs.jsonl"),
        ("release", "annotations.jsonl"),
    ],
)
def test_feature_export_rejects_changed_inputs(
    release: Path,
    pair_snapshot: Path,
    tmp_path: Path,
    root_name: str,
    filename: str,
) -> None:
    root = pair_snapshot if root_name == "snapshot" else release
    path = root / "validation" / filename
    path.write_bytes(path.read_bytes() + b"\n")
    output = tmp_path / "features"

    with pytest.raises(ValueError, match=filename):
        build_applicability_features(release, pair_snapshot, output)
    assert not output.exists()
