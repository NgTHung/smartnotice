"""Measure how much reference evidence survives the ViT5 target format and windowing.

The oracle serializes reference annotations, passes each target through the pinned ViT5
tokenizer (encode, then decode), parses it back to offsets, and compares the result with
the same annotations. Its scores are an upper bound of the format, not model results. It
reads only train and validation, and prints aggregate counts without notice text.

    uv run --extra vit5 python tools/vit5_oracle.py --split data/processed/<release>

With ``--predictions DIR`` it also writes ``validation-predictions.json`` for the first
limit in the format of the extraction scorer, so a scorer run can confirm that it accepts
ViT5 rows before any model is trained.
"""

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from smartnotice.modeling.vit5_constraint import from_tokenizer
from smartnotice.modeling.vit5_data import development_hashes, load_part
from smartnotice.modeling.vit5_examples import (
    PREFIX,
    decode_ids,
    prf,
    surface_form,
    token_counter,
    window_budget,
)
from smartnotice.modeling.vit5_format import (
    UNKNOWN,
    ParseStats,
    build_windows,
    gold_keys,
    linearize,
    merge,
    parse,
    scorer_row,
    window_text,
)
from transformers import AutoTokenizer

MODEL = "VietAI/vit5-base"
REVISION = "2209a38d735ede63e88f5aa52bcdc11a05a37b85"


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


def run(
    documents,
    tokenizer,
    limit: int,
    rows: list[dict] | None = None,
    constraint: bool = False,
    header: int = 0,
) -> dict:
    """Round-trip every window of the documents at one source token limit.

    When ``rows`` is given, the merged document predictions are appended to it as scorer
    rows. With ``constraint``, every reference target is replayed through the quote
    constraint and each reference token it would forbid is counted. ``header`` gives
    later windows up to that many tokens of the notice's leading sentences.
    """
    budget = window_budget(tokenizer, limit)
    count = token_counter(tokenizer)
    surface = surface_form(tokenizer)

    def decode(ids: list[int]) -> str:
        return decode_ids(tokenizer, ids)

    stats = ParseStats()
    expected_spans, predicted_spans, expected_links, predicted_links = set(), set(), set(), set()
    source_lengths, target_lengths, windows_per_doc = [], [], []
    failures = Counter()
    truncated = 0
    blocked_tokens = blocked_targets = target_tokens = 0
    exact_documents = 0
    for document in documents:
        notice, annotation = document.notice, document.annotation
        gold = gold_keys(annotation)
        windows = build_windows(notice, count, budget, header_tokens=header)
        windows_per_doc.append(len(windows))
        predictions = []
        for window in windows:
            built = linearize(annotation, notice, window, surface)
            failures["unquotable_spans"] += built.unquotable_spans
            target = built.text
            text = window_text(notice, window)
            source = count(PREFIX + text) + 1
            source_lengths.append(source)
            truncated += source > limit
            ids = tokenizer(target)["input_ids"]
            target_lengths.append(len(ids))
            if constraint:
                check = from_tokenizer(tokenizer, [text])
                prefix = [tokenizer.pad_token_id]
                blocked = 0
                for token in ids:
                    blocked += token not in set(check.allowed(0, prefix))
                    prefix.append(token)
                blocked_tokens += blocked
                blocked_targets += blocked > 0
                target_tokens += len(ids)
            decoded = decode(ids)
            failures["targets_with_unknown"] += UNKNOWN in decoded
            predictions.append(parse(decoded, notice, window, stats))
        merged = merge(predictions)
        if rows is not None:
            rows.append(scorer_row(notice.doc_id, merged))
        exact_documents += merged.spans == gold.spans and merged.links == gold.links
        tag = notice.doc_id
        expected_spans |= {(tag, *s) for s in gold.spans}
        predicted_spans |= {(tag, *s) for s in merged.spans}
        expected_links |= {(tag, *k) for k in gold.links}
        predicted_links |= {(tag, *k) for k in merged.links}
    lost_links = expected_links - predicted_links
    return {
        "source_token_limit": limit,
        "header_tokens": header,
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
        "constraint": {
            "reference_tokens": target_tokens,
            "blocked_reference_tokens": blocked_tokens,
            "targets_with_blocked_tokens": blocked_targets,
        }
        if constraint
        else None,
    }


def main() -> None:
    """Print and optionally save the oracle summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--limits", type=int, nargs="+", default=[512, 1024, 1536])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--predictions", type=Path, help="directory for scorer rows")
    parser.add_argument("--constraint", action="store_true", help="replay quote constraint")
    parser.add_argument("--header", type=int, nargs="+", default=[0], help="header token caps")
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
        rows: list[dict] = []
        settings = [(limit, header) for limit in args.limits for header in args.header]
        report["results"][part] = [
            run(documents, tokenizer, limit, rows if index == 0 else None, args.constraint, header)
            for index, (limit, header) in enumerate(settings)
        ]
        if args.predictions and part == "validation":
            args.predictions.mkdir(parents=True, exist_ok=True)
            path = args.predictions / "validation-predictions.json"
            path.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
