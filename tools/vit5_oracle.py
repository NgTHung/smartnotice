"""Measure how much reference evidence survives the ViT5 target format and windowing.

The oracle serializes reference annotations in the report's format, passes each target
through the ViT5 tokenizer with the format tokens (encode, then decode), and resolves it
with the same post-processing as model outputs (``parse`` and ``parse_proposal``). Its
scores are an upper bound of the format, not model results. It reads only train and
validation, and prints aggregate counts without notice text.

    uv run --extra vit5 python tools/vit5_oracle.py --split data/processed/<release>
"""

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from smartnotice.modeling.vit5_data import development_hashes, load_part
from smartnotice.modeling.vit5_examples import (
    build_examples,
    decode_ids,
    prf,
    resolve_outputs,
)
from smartnotice.modeling.vit5_format import gold_keys
from smartnotice.modeling.vit5_model import MODEL, REVISION, load_tokenizer


def quantiles(values: list[int]) -> dict:
    """Summarize a length distribution."""
    ordered = sorted(values)

    def at(fraction: float) -> int:
        return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]

    return {
        "n": len(ordered),
        "median": statistics.median(ordered),
        "p95": at(0.95),
        "max": ordered[-1],
    }


def run(documents, tokenizer, limit: int) -> dict:
    """Round-trip every window of the documents at one source token limit."""
    examples, stats = build_examples(documents, tokenizer, limit)
    sources = [len(tokenizer(e.source)["input_ids"]) for e in examples]
    encoded = [tokenizer(e.target)["input_ids"] for e in examples]
    outputs = [decode_ids(tokenizer, ids[:-1]) for ids in encoded]
    predictions, parse_stats = resolve_outputs(documents, examples, outputs)
    expected_spans, predicted_spans, expected_links, predicted_links = set(), set(), set(), set()
    unlinked = 0
    for document in documents:
        doc_id = document.notice.doc_id
        gold = gold_keys(document.annotation)
        linked: set[str] = set()
        for event in document.annotation.events:
            linked |= {event.action_span_id, *(a.span_id for a in event.arguments)}
        unlinked += sum(span.span_id not in linked for span in document.annotation.spans)
        expected_spans |= {(doc_id, *s) for s in gold.spans}
        predicted_spans |= {(doc_id, *s) for s in predictions[doc_id].spans}
        expected_links |= {(doc_id, *k) for k in gold.links}
        predicted_links |= {(doc_id, *k) for k in predictions[doc_id].links}
    lost = expected_links - predicted_links
    return {
        "source_token_limit": limit,
        "documents": len(documents),
        "windows": stats.windows,
        "unquotable_spans": stats.unquotable_spans,
        "spans_outside_events": unlinked,
        "source_tokens": quantiles(sources),
        "windows_over_limit": sum(n > limit for n in sources),
        "target_tokens": quantiles([len(ids) for ids in encoded]),
        "targets_over_limit": sum(len(ids) > limit for ids in encoded),
        "parse": parse_stats.as_dict(),
        "span": prf(expected_spans, predicted_spans),
        "link": prf(expected_links, predicted_links),
        "lost_links_by_role": dict(Counter(k[-1] for k in lost)),
    }


def main() -> None:
    """Print and optionally save the oracle summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--limits", type=int, nargs="+", default=[1024])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    tokenizer = load_tokenizer(MODEL, REVISION)
    report = {
        "model": MODEL,
        "revision": REVISION,
        "release_hashes": development_hashes(args.split),
        "results": {
            part: [run(load_part(args.split, part), tokenizer, n) for n in args.limits]
            for part in ("train", "validation")
        },
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
