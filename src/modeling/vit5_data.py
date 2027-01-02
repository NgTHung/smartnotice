"""Read a frozen split release for ViT5 experiments without opening reserved labels.

The checked file set matches the BamiBERT development loader, so a ViT5 ``run.json``
can carry the same provenance hashes that the shared extraction scorer verifies.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from smartnotice.io import read_jsonl
from smartnotice.labeling.validation import validate_annotation
from smartnotice.schemas import Annotation, Notice

DEVELOPMENT_FILES = (
    "record.json",
    "assignments.jsonl",
    "train/notices.jsonl",
    "train/annotations.jsonl",
    "validation/notices.jsonl",
    "validation/annotations.jsonl",
)
LABELED_PARTS = ("train", "validation")
UNLABELED_PARTS = ("test", "domain_test")


@dataclass(frozen=True)
class Document:
    """Bind a prepared notice to its frozen group and, for development parts, its labels."""

    notice: Notice
    group_id: str
    annotation: Annotation | None = None


def file_sha256(path: Path) -> str:
    """Return the SHA-256 digest of the file bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def development_hashes(root: Path) -> dict[str, str]:
    """Verify and return the release hashes of the training and validation inputs.

    Raises ``ValueError`` when any file differs from the release ``checksums.json``.
    """
    manifest = json.loads((root / "checksums.json").read_text(encoding="utf-8"))
    hashes = {name: file_sha256(root / name) for name in DEVELOPMENT_FILES}
    mismatched = [name for name, digest in hashes.items() if manifest.get(name) != digest]
    if mismatched:
        raise ValueError(f"Release checksum mismatch: {', '.join(mismatched)}")
    return hashes


def load_part(root: Path, part: str) -> list[Document]:
    """Load one split part, verifying its assignment, text hash, and annotations.

    Annotations are read only for train and validation. Test and domain-test notices are
    returned without labels; their reference annotations stay with the scorer. Raises
    ``ValueError`` for an unknown part, checksum mismatch, synthetic notice, missing or
    duplicate document, or an annotation that does not resolve to the prepared text.
    """
    if part not in LABELED_PARTS + UNLABELED_PARTS:
        raise ValueError(f"Unknown split part: {part}")
    development_hashes(root)
    manifest = json.loads((root / "checksums.json").read_text(encoding="utf-8"))
    notice_file = f"{part}/notices.jsonl"
    if manifest.get(notice_file) != file_sha256(root / notice_file):
        raise ValueError(f"Release checksum mismatch: {notice_file}")
    assignments = {}
    for row in read_jsonl(root / "assignments.jsonl"):
        if row["doc_id"] in assignments:
            raise ValueError(f"Duplicate split assignment: {row['doc_id']}")
        assignments[row["doc_id"]] = row
    expected = {doc_id for doc_id, row in assignments.items() if row["split"] == part}
    notices = [Notice.model_validate(row) for row in read_jsonl(root / notice_file)]
    by_id = {notice.doc_id: notice for notice in notices}
    if len(by_id) != len(notices) or set(by_id) != expected:
        raise ValueError(f"Notices in {part} differ from the frozen assignment")
    for notice in notices:
        digest = hashlib.sha256(notice.text.encode("utf-8")).hexdigest()
        if digest != assignments[notice.doc_id]["text_sha256"] or notice.synthetic:
            raise ValueError(f"Unexpected prepared text or synthetic source: {notice.doc_id}")
    if part in UNLABELED_PARTS:
        return [Document(n, assignments[n.doc_id]["group_id"]) for n in notices]
    annotations = [
        Annotation.model_validate(row) for row in read_jsonl(root / part / "annotations.jsonl")
    ]
    if len(annotations) != len(notices) or {a.doc_id for a in annotations} != expected:
        raise ValueError(f"Annotations in {part} differ from the frozen assignment")
    documents = []
    for annotation in annotations:
        notice = by_id[annotation.doc_id]
        validate_annotation(annotation, notice)
        documents.append(Document(notice, assignments[notice.doc_id]["group_id"], annotation))
    return documents
