"""Measure how much reference evidence survives the ViT5 target format and windowing.

The oracle serializes reference annotations, passes each target through the pinned ViT5
tokenizer (encode, then decode), parses it back to offsets, and compares the result with
the same annotations. Its scores are an upper bound of the format, not model results. It
reads only train and validation, and prints aggregate counts without notice text.

    uv run --extra vit5 python tools/vit5_oracle.py --split data/processed/<release>
"""

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from smartnotice.modeling.vit5_data import development_hashes, load_part
from smartnotice.modeling.vit5_format import (
    UNKNOWN,
    ParseStats,
    build_windows,
    gold_keys,
    linearize,
    merge,
    parse,
)
from transformers import AutoTokenizer

MODEL = "VietAI/vit5-base"
REVISION = "2209a38d735ede63e88f5aa52bcdc11a05a37b85"
PREFIX = "trích xuất sự kiện: "


def prf(expected: set, predicted: set) -> dict:
    """Return exact-match precision, recall, F1, and counts."""
    tp = len(expected & predicted)
    return {
        "precision": tp / len(predicted) if predicted else 0.0,
        "recall": tp / len(expected) if expected else 0.0,
        "f1": 2 * tp / (len(expected) + len(predicted)) if expected or predicted else 0.0,
        "matched": tp,
        "predicted": len(predicted),
        "expected": len(expected),
    }


def quantiles(values: list[int]) -> dict:
    """Summarize a length distribution."""
    ordered = sorted(values)

    def at(fraction: float) -> int:
        return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]

    return {
        "n": len(ordered),
        "median": statistics.median(ordered),
        "p90": at(0.9),
        "p95": at(0.95),
        "p99": at(0.99),
        "max": ordered[-1],
    }


def run(documents, tokenizer, limit: int) -> dict:
    """Round-trip every window of the documents at one source token limit."""
    prefix_tokens = len(tokenizer(PREFIX, add_special_tokens=False)["input_ids"])
    budget = limit - prefix_tokens - 1

    def count(text: str) -> int:
        return len(tokenizer(text, add_special_tokens=False)["input_ids"])

    def decode(ids: list[int]) -> str:
        return tokenizer.decode(ids, skip_special_tokens=False, clean_up_tokenization_spaces=False)

    def surface(quote: str) -> str:
        return decode(tokenizer(quote, add_special_tokens=False)["input_ids"])

    stats = ParseStats()
    expected_spans, predicted_spans, expected_links, predicted_links = set(), set(), set(), set()
    source_lengths, target_lengths, windows_per_doc = [], [], []
    failures = Counter()
    truncated = 0
    exact_documents = 0
    for document in documents:
        notice, annotation = document.notice, document.annotation
        gold = gold_keys(annotation)
        windows = build_windows(notice, count, budget)
        windows_per_doc.append(len(windows))
        predictions = []
        for window in windows:
            built = linearize(annotation, notice, window, surface)
            failures["unquotable_spans"] += built.unquotable_spans
            target = built.text
            source = count(PREFIX + notice.text[window.start : window.end]) + 1
            source_lengths.append(source)
            truncated += source > limit
            ids = tokenizer(target)["input_ids"]
            target_lengths.append(len(ids))
            decoded = decode(ids)
            failures["targets_with_unknown"] += UNKNOWN in decoded
            predictions.append(parse(decoded, notice, window, stats))
        merged = merge(predictions)
        exact_documents += merged.spans == gold.spans and merged.links == gold.links
        tag = notice.doc_id
        expected_spans |= {(tag, *s) for s in gold.spans}
        predicted_spans |= {(tag, *s) for s in merged.spans}
        expected_links |= {(tag, *k) for k in gold.links}
        predicted_links |= {(tag, *k) for k in merged.links}
    lost_links = expected_links - predicted_links
    return {
        "source_token_limit": limit,
        "window_token_budget": budget,
        "documents": len(documents),
        "windows": quantiles(windows_per_doc) | {"total": sum(windows_per_doc)},
        "documents_with_several_windows": sum(n > 1 for n in windows_per_doc),
        "source_tokens": quantiles(source_lengths),
        "windows_over_limit": truncated,
        "target_tokens": quantiles(target_lengths),
        "targets_over_512": sum(n > 512 for n in target_lengths),
        "targets_over_768": sum(n > 768 for n in target_lengths),
        "failures": dict(failures),
        "parse": stats.as_dict(),
        "span": prf(expected_spans, predicted_spans),
        "link": prf(expected_links, predicted_links),
        "lost_links_by_role": dict(Counter(k[-1] for k in lost_links)),
        "documents_reconstructed_exactly": exact_documents,
    }


def main() -> None:
    """Print and optionally save the oracle summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--limits", type=int, nargs="+", default=[512, 1024, 1536])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=REVISION)
    report = {
        "model": MODEL,
        "revision": REVISION,
        "tokenizer_class": type(tokenizer).__name__,
        "prefix": PREFIX,
        "release_hashes": development_hashes(args.split),
        "results": {},
    }
    for part in ("train", "validation"):
        documents = load_part(args.split, part)
        report["results"][part] = [run(documents, tokenizer, limit) for limit in args.limits]
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
