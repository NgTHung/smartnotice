"""Freeze silver event/profile examples from an existing grouped release."""

import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from platform import python_version
from random import Random
from tempfile import TemporaryDirectory
from typing import get_args

from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.llm import json_sha256
from smartnotice.labeling.pairs import build_pairs
from smartnotice.labeling.profiles import generate_profiles
from smartnotice.preprocessing.split import DEFAULT_SEED
from smartnotice.schemas import Annotation, Applicability, Notice

DEFAULT_PROFILE_COUNT = 32
_SPLITS = ("train", "validation")
_ASSIGNMENTS = "assignments.jsonl"
_RECORD = "record.json"
_CHECKSUMS = "checksums.json"
_INPUTS = (
    _ASSIGNMENTS,
    _RECORD,
    *(f"{split}/{name}.jsonl" for split in _SPLITS for name in ("notices", "annotations")),
)
_OUTPUTS = (
    "profiles.jsonl",
    _ASSIGNMENTS,
    *(f"{split}/pairs.jsonl" for split in _SPLITS),
)


def _file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _verify_source(split_dir: Path) -> dict[str, str]:
    manifest = (split_dir / _CHECKSUMS).read_bytes()
    expected = json.loads(manifest)
    if not isinstance(expected, dict):
        raise ValueError("Release checksums.json must map file names to SHA-256 hashes")
    hashes = {_CHECKSUMS: sha256(manifest).hexdigest()}
    for name in _INPUTS:
        digest = _file_sha256(split_dir / name)
        if expected.get(name) != digest:
            raise ValueError(f"Release checksum mismatch for {name}")
        hashes[name] = digest
    return hashes


def _load_assignments(path: Path) -> dict[str, dict[str, str]]:
    assignments: dict[str, dict[str, str]] = {}
    group_splits: dict[str, set[str]] = defaultdict(set)
    fields = ("doc_id", "group_id", "split", "text_sha256")
    for number, row in enumerate(read_jsonl(path), 1):
        if not isinstance(row, dict) or any(
            not isinstance(row.get(field), str) or not row[field] for field in fields
        ):
            raise ValueError(f"Invalid frozen assignment at row {number}")
        doc_id, group_id, split, _ = (row[field] for field in fields)
        if doc_id in assignments:
            raise ValueError(f"Duplicate frozen assignment for {doc_id}")
        if split not in (*_SPLITS, "test", "domain_test", "excluded"):
            raise ValueError(f"Unknown split in frozen assignment for {doc_id}")
        assignments[doc_id] = {field: row[field] for field in fields}
        group_splits[group_id].add(split)
    for group, splits in group_splits.items():
        if len(splits) > 1 and splits.intersection(_SPLITS):
            raise ValueError(f"Frozen group {group} crosses splits: {', '.join(sorted(splits))}")
    return assignments


def _load_partition(
    directory: Path, split: str, assignments: dict[str, dict[str, str]]
) -> tuple[list[Notice], list[Annotation]]:
    notices = [Notice.model_validate(row) for row in read_jsonl(directory / "notices.jsonl")]
    annotations = [
        Annotation.model_validate(row) for row in read_jsonl(directory / "annotations.jsonl")
    ]
    expected = {doc_id for doc_id, row in assignments.items() if row["split"] == split}
    if not expected or len(notices) != len(expected) or {n.doc_id for n in notices} != expected:
        raise ValueError(f"{split} notices must match the frozen document assignments")
    if len(annotations) != len(expected) or {a.doc_id for a in annotations} != expected:
        raise ValueError(f"{split} requires exactly one annotation per assigned document")
    for notice in notices:
        if notice.domain_holdout:
            raise ValueError(f"Reserved notice {notice.doc_id} appears in {split}")
        if (
            sha256(notice.text.encode("utf-8")).hexdigest()
            != assignments[notice.doc_id]["text_sha256"]
        ):
            raise ValueError(
                f"Prepared text differs from the frozen assignment for {notice.doc_id}"
            )
    return notices, annotations


def freeze_applicability_data(
    split_dir: Path,
    output_dir: Path,
    *,
    profile_count: int = DEFAULT_PROFILE_COUNT,
    seed: int = DEFAULT_SEED,
) -> dict:
    """Write a reusable silver-label snapshot for frozen train and validation.

    Verify the release and document assignments, then sample `profile_count`
    synthetic profiles using only training constraints. Both partitions use
    that same ordered panel. Return the saved inventory and file hashes.

    Raise ValueError for invalid inputs or an undersized profile bank, and
    FileExistsError if the destination already exists.
    """
    split_dir = split_dir.resolve()
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"Snapshot output already exists: {output_dir}")
    if output_dir.resolve().is_relative_to(split_dir):
        raise ValueError("Snapshot output must be outside the frozen release")
    if profile_count < 1:
        raise ValueError("Profile count must be positive")

    source_hashes = _verify_source(split_dir)
    source_record = json.loads((split_dir / _RECORD).read_bytes())
    if not isinstance(source_record, dict):
        raise ValueError("Release record.json must contain an object")
    assignments = _load_assignments(split_dir / _ASSIGNMENTS)
    partitions = {
        split: _load_partition(split_dir / split, split, assignments) for split in _SPLITS
    }
    constraints = [
        constraint
        for annotation in partitions["train"][1]
        for constraint in annotation.audience_constraints
    ]
    bank = sorted(generate_profiles(constraints, seed), key=lambda profile: profile.profile_id)
    if profile_count > len(bank):
        raise ValueError(f"Requested {profile_count} profiles but train supplies {len(bank)}")
    panel = sorted(Random(seed).sample(bank, profile_count), key=lambda profile: profile.profile_id)
    profiles = [profile.model_dump(mode="json") for profile in panel]
    record = {
        "dataset_release": split_dir.name,
        "seed": seed,
        "profile_count": profile_count,
        "profile_bank_count": len(bank),
        "profile_set_sha256": json_sha256(profiles),
        "label_origin": "constraint_rule",
        "assume_all_students_without_audience": False,
        "source_sha256": source_hashes,
        "source_review": {
            key: source_record[key]
            for key in ("annotation_origin", "gold_ready", "manual_group_review_completed")
            if key in source_record
        },
        "python_version": python_version(),
        "uv_lock_sha256": _file_sha256(Path("uv.lock")) if Path("uv.lock").is_file() else None,
        "splits": {},
    }
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".applicability-", dir=output_dir.parent) as temporary:
        staging = Path(temporary)
        write_jsonl(staging / "profiles.jsonl", profiles)
        for split, (notices, annotations) in partitions.items():
            pairs = build_pairs(notices, annotations, panel)
            if not pairs:
                raise ValueError(f"{split} has no events to pair with profiles")
            counts = Counter(row["label"] for row in pairs)
            record["splits"][split] = {
                "documents": len(notices),
                "synthetic_documents": sum(notice.synthetic for notice in notices),
                "groups": len({assignments[notice.doc_id]["group_id"] for notice in notices}),
                "events": sum(len(annotation.events) for annotation in annotations),
                "pairs": len(pairs),
                "labels": {label: counts[label] for label in get_args(Applicability)},
            }
            write_jsonl(staging / split / "pairs.jsonl", pairs)

        assignment_bytes = (split_dir / _ASSIGNMENTS).read_bytes()
        if sha256(assignment_bytes).hexdigest() != source_hashes[_ASSIGNMENTS]:
            raise ValueError("Frozen assignments changed during snapshot creation")
        (staging / _ASSIGNMENTS).write_bytes(assignment_bytes)
        record["output_sha256"] = {name: _file_sha256(staging / name) for name in _OUTPUTS}
        (staging / _RECORD).write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"Snapshot output already exists: {output_dir}")
        staging.rename(output_dir)
    return record
