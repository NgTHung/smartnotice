"""Load hash-bound reviewed spans using frozen document assignments."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError
from smartnotice.io import read_jsonl, text_sha256
from smartnotice.labeling.candidates import build_candidate_targets, project_annotation_spans
from smartnotice.schemas import Notice, Span, SpanReview, SplitAssignment

DEVELOPMENT = ("train", "validation")
HOLDOUTS = ("test", "domain_test")


def _index(path):
    rows = read_jsonl(path)
    if any(
        not isinstance(row, dict) or not isinstance(row.get("doc_id"), str) or not row["doc_id"]
        for row in rows
    ):
        raise ValueError(f"Expected document IDs in {path.name}")
    indexed = {row["doc_id"]: row for row in rows}
    if len(indexed) != len(rows):
        raise ValueError(f"Duplicate document IDs in {path.name}")
    return indexed


def file_sha256(path: Path) -> str:
    """Return the SHA-256 digest of the exact input file bytes."""
    return sha256(path.read_bytes()).hexdigest()


def read_candidate_notices(path: Path) -> dict[str, Notice]:
    """Read unique prepared notices and avoid including their text in validation errors."""
    result = {}
    for doc_id, row in _index(path).items():
        try:
            result[doc_id] = Notice.model_validate(row)
        except ValueError:
            raise ValueError(f"Invalid prepared notice: {doc_id}") from None
    return result


@dataclass
class ReviewedNotice:
    """Bind a prepared notice and annotation to a review and frozen group."""

    notice: Notice
    annotation: dict
    spans: list[Span]
    review: SpanReview
    group_id: str


class CandidateCorpus:
    """Load review ledgers and validate the frozen assignment before reading split text."""

    def __init__(
        self, snapshot: Path, reviews: Path | None = None, *, synthetic: bool | None = None
    ):
        self.snapshot = snapshot
        self.synthetic = synthetic
        self.assignment_path = snapshot / "assignments.jsonl"
        self.assignments = _index(self.assignment_path)
        self.review_rows = _index(reviews) if reviews is not None else {}
        self.hashes = {"assignments": file_sha256(self.assignment_path)}
        if reviews is not None:
            self.hashes["span_reviews"] = file_sha256(reviews)
        if not self.review_rows.keys() <= self.assignments.keys():
            raise ValueError("Span review ledger includes documents outside the frozen assignments")
        groups = defaultdict(set)
        group_by_text = {}
        for doc_id, row in self.assignments.items():
            try:
                assignment = SplitAssignment.model_validate(row)
            except ValidationError as exc:
                fields = ", ".join(str(error["loc"][0]) for error in exc.errors())
                raise ValueError(f"Invalid assignment for {doc_id}: {fields}") from None
            first_doc, first_group = group_by_text.setdefault(
                assignment.text_sha256, (doc_id, assignment.group_id)
            )
            if first_group != assignment.group_id:
                raise ValueError(
                    f"Identical prepared text belongs to different groups: {first_doc} and {doc_id}"
                )
            groups[assignment.group_id].add(assignment.split)
        if any(
            len(splits) > 1 and splits != {"domain_test", "excluded"} for splits in groups.values()
        ):
            raise ValueError("Evaluation group crosses frozen splits")
        self.group_count = len(groups)
        self.split_settings = {
            key: sorted({row[key] for row in self.assignments.values() if row.get(key) is not None})
            for key in ("seed", "similarity")
        }
        self.source_groups = {}
        self.summary = {}

    def load_snapshot(self, split: str) -> tuple[dict[str, Notice], dict[str, dict]]:
        """Load version-matched notices and annotations without requiring reviews."""
        expected = {doc_id for doc_id, row in self.assignments.items() if row["split"] == split}
        folder = self.snapshot / split
        notice_path = folder / "notices.jsonl"
        annotation_path = folder / "annotations.jsonl"
        notices = read_candidate_notices(notice_path)
        annotations = _index(annotation_path)
        if notices.keys() != expected or not annotations.keys() <= expected:
            raise ValueError(f"Input IDs do not match frozen assignments for {split}")
        frozen_group_by_source = {}
        for doc_id, notice in notices.items():
            assignment = self.assignments[doc_id]
            if text_sha256(notice) != assignment.get("text_sha256"):
                raise ValueError(f"Prepared text hash differs from frozen assignment: {doc_id}")
            if self.synthetic is not None and notice.synthetic != self.synthetic:
                raise ValueError(f"Synthetic flag differs from run mode: {doc_id}")
            if (split == "domain_test" and notice.source_type != "web") or (
                notice.domain_holdout and split != "domain_test"
            ):
                raise ValueError(f"Invalid domain assignment: {doc_id}")
            previous = self.source_groups.setdefault(notice.group_id, split)
            if previous != split:
                raise ValueError("Prepared notices from one source group cross evaluated splits")
            frozen_group = frozen_group_by_source.setdefault(
                notice.group_id, assignment["group_id"]
            )
            if frozen_group != assignment["group_id"]:
                raise ValueError("One source group belongs to different frozen groups")
        self.hashes[f"{split}_notices"] = file_sha256(notice_path)
        self.hashes[f"{split}_annotations"] = file_sha256(annotation_path)
        return notices, annotations

    def reviewed_notice(self, notice: Notice, annotation: dict | None) -> ReviewedNotice:
        """Bind a supplied notice and annotation to its matching completed review."""
        doc_id = notice.doc_id
        try:
            review = SpanReview.model_validate(self.review_rows.get(doc_id))
        except ValueError:
            raise ValueError(f"Missing or invalid span review: {doc_id}") from None
        assignment = self.assignments[doc_id]
        if assignment["split"] in HOLDOUTS and review.annotation_origin == "machine_assisted":
            raise ValueError(
                f"Held-out evaluation requires independent or adjudicated spans: {doc_id}"
            )
        if annotation is None:
            raise ValueError(f"Missing annotation for reviewed document: {doc_id}")
        build_candidate_targets(notice, [], annotation, review)
        return ReviewedNotice(
            notice,
            annotation,
            project_annotation_spans(notice, annotation),
            review,
            assignment["group_id"],
        )

    def load(self, split: str) -> list[ReviewedNotice]:
        """Return reviewed documents and count all assigned documents in the split.

        Held-out labels must be independent or adjudicated. Only reviewed
        documents contribute to metrics and training.
        """
        if not any(self.assignments[doc_id]["split"] == split for doc_id in self.review_rows):
            raise ValueError(f"No completed SpanReview records for {split}")
        notices, annotations = self.load_snapshot(split)
        results = [
            self.reviewed_notice(notice, annotations.get(doc_id))
            for doc_id, notice in notices.items()
            if doc_id in self.review_rows
        ]
        self.summary[split] = {
            "assigned": len(notices),
            "reviewed": len(results),
            "sources": dict(Counter(item.notice.source_type for item in results)),
            "origins": dict(Counter(item.review.annotation_origin for item in results)),
            "groups": len({item.group_id for item in results}),
        }
        return results
