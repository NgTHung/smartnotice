import json
from pathlib import Path

import pytest
from smartnotice.io import file_sha256, read_jsonl, write_jsonl
from smartnotice.labeling.applicability_snapshot import freeze_applicability_data
from smartnotice.modeling.bamibert_data import load_bamibert_data
from test_applicability_snapshot import release as release


@pytest.fixture
def snapshot(release: Path, tmp_path: Path) -> Path:
    destination = tmp_path / "frozen"
    freeze_applicability_data(release, destination, profile_count=3, seed=7)
    return destination


def test_bamibert_uses_frozen_pair_order_and_inference_text(release: Path, snapshot: Path) -> None:
    data = load_bamibert_data(release, snapshot)
    assert set(data.partitions) == {"train", "validation"}
    assert data.record["profile_count"] == 3
    assignments = {
        row["doc_id"]: row["group_id"] for row in read_jsonl(release / "assignments.jsonl")
    }
    for split, cohort in (("train", 2024), ("validation", 2099)):
        source = read_jsonl(snapshot / split / "pairs.jsonl")
        pairs = data.partitions[split]
        assert data.inventory[split]["pairs"] == len(pairs) == 6
        assert data.inventory[split]["events"] == 2
        assert data.inventory[split]["groups"] == 1
        for pair, row in zip(pairs, source, strict=True):
            assert pair.metadata() == {
                "doc_id": row["doc_id"],
                "event_id": row["event_id"],
                "profile_id": row["profile_id"],
                "group_id": assignments[row["doc_id"]],
                "label": row["label"],
            }
            if row["event_id"] == "e1":
                assert pair.context == (
                    f"Công việc: Nộp hồ sơ\nĐối tượng: sinh viên khóa {cohort}\n"
                    f"Nộp hồ sơ cho sinh viên khóa {cohort}."
                )
            else:
                assert pair.context == "Công việc: Tra cứu\nTra cứu."
            value = row["profile"]["cohort"]
            assert pair.profile_text.startswith(
                f"Khóa tuyển sinh: {value if value is not None else 'chưa cung cấp'} | "
            )
            assert row["rule_reason"] not in pair.context
            assert pair.doc_id not in pair.context
            assert pair.profile_id not in pair.profile_text
    assert data.input_hashes["snapshot"]["record.json"] == file_sha256(snapshot / "record.json")


def test_bamibert_rejects_tampered_pairs(release: Path, snapshot: Path) -> None:
    path = snapshot / "validation/pairs.jsonl"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="Snapshot checksum mismatch"):
        load_bamibert_data(release, snapshot)


@pytest.mark.parametrize(
    "change", ["duplicate", "unknown_event", "wrong_evidence", "missing_profile"]
)
def test_bamibert_rejects_inconsistent_pair_joins(
    release: Path, snapshot: Path, change: str
) -> None:
    name = "validation/pairs.jsonl"
    path = snapshot / name
    rows = read_jsonl(path)
    if change == "duplicate":
        rows[0] = rows[1]
    elif change == "unknown_event":
        rows[0]["event_id"] = "unknown"
    elif change == "wrong_evidence":
        rows[0]["event_text"] = "Bằng chứng đã thay đổi."
    else:
        rows.pop(0)
    write_jsonl(path, rows)
    record_path = snapshot / "record.json"
    record = json.loads(record_path.read_bytes())
    record["output_sha256"][name] = file_sha256(path)
    record_path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown event/profile|verified evidence|complete frozen"):
        load_bamibert_data(release, snapshot)
