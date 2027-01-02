"""Verify frozen train and validation inputs for grouped applicability runs."""

import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from smartnotice.io import file_sha256, read_jsonl
from smartnotice.schemas import Annotation, Notice

_SPLITS = ("train", "validation")
_ASSIGNMENTS = "assignments.jsonl"
_RECORD = "record.json"
_CHECKSUMS = "checksums.json"
_INPUTS = (
    _ASSIGNMENTS,
    _RECORD,
    *(f"{split}/{name}.jsonl" for split in _SPLITS for name in ("notices", "annotations")),
)


def _verify_source(split_dir: Path) -> dict[str, str]:
    manifest = (split_dir / _CHECKSUMS).read_bytes()
    expected = json.loads(manifest)
    if not isinstance(expected, dict):
        raise ValueError("Release checksums.json must map file names to SHA-256 hashes")
    hashes = {_CHECKSUMS: sha256(manifest).hexdigest()}
    for name in _INPUTS:
        digest = file_sha256(split_dir / name)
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
