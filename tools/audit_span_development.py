"""Summarize candidate research inputs without exporting notice text."""

import argparse
import json
import platform
from collections import Counter
from pathlib import Path

from smartnotice.labeling.candidate_data import DEVELOPMENT, CandidateCorpus, file_sha256
from smartnotice.labeling.candidates import project_annotation_spans


def main() -> None:
    """Print aggregate split and span evidence as JSON for a frozen split directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--span-reviews", type=Path)
    args = parser.parse_args()
    corpus = CandidateCorpus(args.snapshot, args.span_reviews)

    development = {}
    used_reviews = set()
    for split in DEVELOPMENT:
        notices, annotations = corpus.load_snapshot(split)
        span_counts = Counter()
        counts = Counter()
        verified = Counter()
        sources = Counter()
        for doc_id, notice in notices.items():
            sources[notice.source_type] += 1
            annotation = annotations.get(doc_id)
            if doc_id in corpus.review_rows:
                reviewed = corpus.reviewed_notice(notice, annotation)
                used_reviews.add(doc_id)
                verified[reviewed.review.annotation_origin] += 1
                spans = reviewed.spans
            elif annotation is not None:
                spans = project_annotation_spans(notice, annotation)
            else:
                continue
            span_counts.update(label for label, _, _ in {(s.label, s.start, s.end) for s in spans})
            counts["span_rows"] += len(spans)
        development[split] = {
            "documents": len(notices),
            "sources": dict(sources),
            "annotated_documents_with_valid_spans": len(annotations),
            "span_rows": counts["span_rows"],
            "distinct_typed_spans": dict(span_counts),
            "complete_span_reviews_by_origin": dict(verified),
        }
    if corpus.review_rows.keys() != used_reviews:
        raise ValueError("Span review input contains documents outside the development splits")

    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "sha256": corpus.hashes,
                "uv_lock_sha256": file_sha256(Path("uv.lock")),
                "assignment_counts": dict(
                    Counter(row["split"] for row in corpus.assignments.values())
                ),
                "assignment_seeds": corpus.split_settings["seed"],
                "assignment_similarities": corpus.split_settings["similarity"],
                "group_count": corpus.group_count,
                "development": development,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
