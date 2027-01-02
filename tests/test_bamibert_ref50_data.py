import json
from hashlib import sha256
from pathlib import Path

import pytest

pytest.importorskip("sklearn")

from smartnotice.io import file_sha256, read_jsonl, write_jsonl  # noqa: E402
from smartnotice.labeling.llm import json_sha256  # noqa: E402
from smartnotice.labeling.pairs import build_pairs  # noqa: E402
from smartnotice.modeling.bamibert_ref50_data import load_ref50_data  # noqa: E402
from smartnotice.schemas import Annotation, Notice, Profile  # noqa: E402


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


@pytest.fixture
def snapshot(release: Path, tmp_path: Path) -> Path:
    ref = tmp_path / "reference"
    ref.mkdir()
    profiles = [Profile(profile_id=f"p{cohort}", cohort=cohort) for cohort in (2024, 2099, 2025)]
    bank = [profile.model_dump(mode="json") for profile in profiles]
    assignments = {
        row["doc_id"]: row["group_id"] for row in read_jsonl(release / "assignments.jsonl")
    }
    sample, pairs, folds = [], [], []
    inventories = {}
    for fold, split in enumerate(("train", "validation")):
        split_pairs = []
        notices = [
            Notice.model_validate(row) for row in read_jsonl(release / split / "notices.jsonl")
        ]
        annotations = [
            Annotation.model_validate(row)
            for row in read_jsonl(release / split / "annotations.jsonl")
        ]
        for row in build_pairs(notices, annotations, profiles):
            skip = 0 if row["event_id"] == "e1" else 2
            if row["profile_id"] == bank[skip]["profile_id"]:
                continue
            split_pairs.append(row)
            sample.append(
                {key: row[key] for key in ("doc_id", "event_id", "profile_id", "label")}
                | {"source_type": "email", "group_id": assignments[row["doc_id"]], "split": split}
            )
        pairs.extend(split_pairs)
        folds.append({"seed": 42, "group_id": assignments[split_pairs[0]["doc_id"]], "fold": fold})
        inventories[split] = {
            "documents": 1,
            "groups": 1,
            "events": 2,
            "pairs": 4,
            "pairs_by_source": {"email": 4},
            "labels": {
                label: sum(row["label"] == label for row in split_pairs)
                for label in ("APPLIES", "NOT_APPLIES", "UNCLEAR")
            },
        }
    inventories["pool"] = {
        "documents": 2,
        "groups": 2,
        "events": 4,
        "pairs": 8,
        "pairs_by_source": {"email": 8},
        "labels": {
            label: sum(row["label"] == label for row in pairs)
            for label in ("APPLIES", "NOT_APPLIES", "UNCLEAR")
        },
    }
    files = {
        "profiles.jsonl": bank,
        "sample.jsonl": sample,
        "folds.jsonl": folds,
        "pairs.jsonl": pairs,
    }
    for name, rows in files.items():
        write_jsonl(ref / name, rows)
    release_hashes = json.loads((release / "checksums.json").read_bytes())
    (ref / "record.json").write_text(
        json.dumps(
            {
                "label_origin": "constraint_rule",
                "source_sha256": {
                    name: digest
                    for name, digest in release_hashes.items()
                    if name in {"assignments.jsonl", "record.json"} or "/" in name
                },
                "output_sha256": {name: file_sha256(ref / name) for name in files},
                "reference_sample_sha256_from_report": file_sha256(ref / "sample.jsonl"),
                "d1_2b_folds_sha256_from_report": file_sha256(ref / "folds.jsonl"),
                "profile_count": 3,
                "profiles_per_event": 2,
                "profile_set_sha256": json_sha256(bank),
                "splits": inventories,
                "cross_validation": {
                    "42": [{"fold": fold, "fit_pairs": 4, "held_out_pairs": 4} for fold in range(2)]
                },
            }
        ),
        encoding="utf-8",
    )
    return ref


def test_reference_data_preserves_non_cartesian_pairs_and_folds(release: Path, snapshot: Path):
    data = load_ref50_data(release, snapshot)
    assert len(data.pairs) == 8
    assert len(data.folds[42]) == 2
    assert sum(data.folds[42][pair.group_id] == 0 for pair in data.pairs) == 4
    for pair, row in zip(data.pairs, read_jsonl(snapshot / "sample.jsonl"), strict=True):
        assert pair.metadata() == {key: row[key] for key in pair.metadata()}
        assert data.partitions[pair.doc_id] == row["split"]
        assert data.source_types[pair.doc_id] == row["source_type"]
        assert "Công việc:" in pair.context
        assert pair.profile_text.startswith("Khóa tuyển sinh:")


@pytest.mark.parametrize(
    ("name", "change", "error"),
    [
        ("sample.jsonl", "missing_pair", "cover each eligible event"),
        ("sample.jsonl", "wrong_split", "disagrees with frozen group"),
        ("folds.jsonl", "duplicate_group", "repeats a group"),
        ("folds.jsonl", "missing_group", "cover every sampled group"),
        ("folds.jsonl", "bad_hash", "checksum mismatch"),
    ],
)
def test_reference_data_rejects_changed_membership(
    release: Path, snapshot: Path, name: str, change: str, error: str
):
    path = snapshot / name
    rows = read_jsonl(path)
    if change in ("missing_pair", "missing_group", "bad_hash"):
        rows.pop()
    elif change == "wrong_split":
        rows[0]["split"] = "domain_test"
    else:
        rows.append(rows[0])
    write_jsonl(path, rows)
    if change != "bad_hash":
        record_path = snapshot / "record.json"
        record = json.loads(record_path.read_bytes())
        digest = file_sha256(path)
        record["output_sha256"][name] = digest
        anchor = {
            "sample.jsonl": "reference_sample_sha256_from_report",
            "folds.jsonl": "d1_2b_folds_sha256_from_report",
        }
        record[anchor[name]] = digest
        record_path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        load_ref50_data(release, snapshot)
