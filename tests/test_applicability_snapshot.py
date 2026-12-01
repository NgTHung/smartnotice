import json
from hashlib import sha256
from pathlib import Path

import pytest
from smartnotice.cli import main
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.applicability_snapshot import freeze_applicability_data
from smartnotice.labeling.llm import json_sha256


def _document(cohort: int) -> tuple[dict, dict]:
    action = "Nộp hồ sơ"
    audience = f"sinh viên khóa {cohort}"
    first_sentence = f"{action} cho {audience}."
    second_sentence = "Tra cứu."
    text = f"{first_sentence}\n{second_sentence}"
    raw_sha256 = sha256(text.encode("utf-8")).hexdigest()
    doc_id = raw_sha256[:20]
    second_start = len(first_sentence) + 1
    audience_start = first_sentence.index(audience)
    notice = {
        "doc_id": doc_id,
        "source_type": "email",
        "source_ref": raw_sha256,
        "raw_sha256": raw_sha256,
        "reference_date_origin": "missing",
        "text": text,
        "sentences": [
            {"sentence_id": "s1", "start": 0, "end": len(first_sentence), "text": first_sentence},
            {
                "sentence_id": "s2",
                "start": second_start,
                "end": len(text),
                "text": second_sentence,
            },
        ],
        "group_id": doc_id,
        "synthetic": True,
        "redaction_count": 0,
    }
    annotation = {
        "doc_id": doc_id,
        "annotator_id": "synthetic",
        "spans": [
            {"span_id": "a1", "label": "ACTION", "start": 0, "end": len(action), "text": action},
            {
                "span_id": "u1",
                "label": "AUDIENCE",
                "start": audience_start,
                "end": audience_start + len(audience),
                "text": audience,
            },
            {
                "span_id": "a2",
                "label": "ACTION",
                "start": second_start,
                "end": len(text) - 1,
                "text": second_sentence[:-1],
            },
        ],
        "events": [
            {
                "event_id": "e1",
                "action_span_id": "a1",
                "arguments": [{"span_id": "u1"}],
                "evidence_sentence_ids": ["s1"],
            },
            {
                "event_id": "e2",
                "action_span_id": "a2",
                "arguments": [],
                "evidence_sentence_ids": ["s2"],
            },
        ],
        "audience_constraints": [
            {"audience_span_id": "u1", "scope": "listed", "cohorts": [cohort]}
        ],
    }
    return notice, annotation


def _write_checksums(release: Path) -> None:
    checksums = {
        path.relative_to(release).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in release.rglob("*")
        if path.is_file() and path.name != "checksums.json"
    }
    (release / "checksums.json").write_text(json.dumps(checksums), encoding="utf-8")


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "synthetic-release"
    assignments = []
    for split, cohort in (("train", 2024), ("validation", 2099)):
        notice, annotation = _document(cohort)
        write_jsonl(root / split / "notices.jsonl", [notice])
        write_jsonl(root / split / "annotations.jsonl", [annotation])
        assignments.append(
            {
                "doc_id": notice["doc_id"],
                "split": split,
                "group_id": notice["group_id"],
                "text_sha256": sha256(notice["text"].encode("utf-8")).hexdigest(),
                "seed": 42,
                "similarity": 0.8,
            }
        )
    reserved_hash = sha256(b"synthetic reserved notice").hexdigest()
    assignments.append(
        {
            "doc_id": reserved_hash[:20],
            "split": "domain_test",
            "group_id": reserved_hash[:20],
            "text_sha256": reserved_hash,
            "seed": 42,
            "similarity": 0.8,
        }
    )
    write_jsonl(root / "assignments.jsonl", assignments)
    (root / "record.json").write_text(
        json.dumps(
            {
                "gold_ready": False,
                "manual_group_review_completed": False,
                "annotation_origin": "synthetic_fixture",
                "selected_seed": 42,
                "similarity": 0.8,
            }
        ),
        encoding="utf-8",
    )
    _write_checksums(root)
    return root


def test_freeze_reuses_train_profiles_and_split_assignments(release, tmp_path):
    output = tmp_path / "frozen"
    main(
        [
            "freeze-applicability-data",
            "--split-dir",
            str(release),
            "--output",
            str(output),
            "--profile-count",
            "3",
            "--seed",
            "7",
        ]
    )

    record = json.loads((output / "record.json").read_text(encoding="utf-8"))
    profiles = read_jsonl(output / "profiles.jsonl")
    assert record["seed"] == 7
    assert record["profile_count"] == len(profiles) == 3
    assert record["profile_set_sha256"] == json_sha256(profiles)
    assert {profile["cohort"] for profile in profiles} <= {2023, 2024, 2025, None}
    assert record["label_origin"] == "constraint_rule"
    assert (output / "assignments.jsonl").read_bytes() == (
        release / "assignments.jsonl"
    ).read_bytes()

    for split in ("train", "validation"):
        notice = read_jsonl(release / split / "notices.jsonl")[0]
        pairs = read_jsonl(output / split / "pairs.jsonl")
        assert {pair["doc_id"] for pair in pairs} == {notice["doc_id"]}
        assert {(pair["event_id"], pair["profile_id"]) for pair in pairs} == {
            (event_id, profile["profile_id"]) for event_id in ("e1", "e2") for profile in profiles
        }
        assert {pair["label"] for pair in pairs if pair["event_id"] == "e2"} == {"UNCLEAR"}
        assert {pair["profile_set_sha256"] for pair in pairs} == {record["profile_set_sha256"]}
        assert record["splits"][split]["documents"] == 1
        assert record["splits"][split]["events"] == 2
        assert record["splits"][split]["pairs"] == len(pairs) == 6
        assert sum(record["splits"][split]["labels"].values()) == 6

    replay = tmp_path / "replay"
    freeze_applicability_data(release, replay, profile_count=3, seed=7)
    for name in ("profiles.jsonl", "train/pairs.jsonl", "validation/pairs.jsonl"):
        assert (output / name).read_bytes() == (replay / name).read_bytes()


def test_freeze_rejects_tampered_annotation_before_writing(release, tmp_path):
    path = release / "validation" / "annotations.jsonl"
    path.write_bytes(path.read_bytes() + b"\n")
    output = tmp_path / "frozen"

    with pytest.raises(ValueError, match="validation/annotations.jsonl"):
        freeze_applicability_data(release, output, profile_count=3)
    assert not output.exists()


@pytest.mark.parametrize("other_split", ["validation", "domain_test"])
def test_freeze_rejects_development_groups_spanning_splits(release, tmp_path, other_split):
    assignments = read_jsonl(release / "assignments.jsonl")
    training_group = next(row["group_id"] for row in assignments if row["split"] == "train")
    next(row for row in assignments if row["split"] == other_split)["group_id"] = training_group
    write_jsonl(release / "assignments.jsonl", assignments)
    _write_checksums(release)
    output = tmp_path / "frozen"

    with pytest.raises(ValueError, match="(?i)group"):
        freeze_applicability_data(release, output, profile_count=3)
    assert not output.exists()
