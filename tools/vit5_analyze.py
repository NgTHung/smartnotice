"""Break down ViT5 validation errors by type, label, role, source, and length.

Reads scorer rows (``<part>-predictions.json``) and the labeled validation part, then
prints aggregate counts only. It never prints notice text. Categories follow the error
taxonomy in the ViT5 plan:

- span: exact, wrong label (same boundary), boundary overlap (same label), overlap with
  another label, spurious (no overlap), missed
- link: exact, wrong role (same endpoints), wrong action (same argument and role),
  argument boundary error (same action, overlapping argument), spurious, missed

    uv run --extra vit5 python tools/vit5_analyze.py --split <release> \
        --predictions <run>/validation-predictions.json --output <run>/analysis.json
"""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from smartnotice.modeling.vit5_data import load_part
from smartnotice.modeling.vit5_examples import prf, single_role_links
from smartnotice.modeling.vit5_format import gold_keys


def overlaps(a, b) -> bool:
    """Return whether two half-open spans share at least one character."""
    return a[0] < b[1] and b[0] < a[1]


def span_errors(gold: set, predicted: set) -> Counter:
    """Classify predicted spans against gold spans of one document."""
    result = Counter()
    for span in predicted:
        if span in gold:
            result["exact"] += 1
        elif any(g[:2] == span[:2] for g in gold):
            result["wrong_label"] += 1
        elif any(overlaps(g, span) and g[2] == span[2] for g in gold):
            result["boundary_same_label"] += 1
        elif any(overlaps(g, span) for g in gold):
            result["overlap_other_label"] += 1
        else:
            result["spurious"] += 1
    result["missed"] = len(gold - predicted)
    return result


def link_errors(gold: set, predicted: set) -> Counter:
    """Classify predicted links against gold links of one document."""
    result = Counter()
    for action, argument, role in predicted:
        if (action, argument, role) in gold:
            result["exact"] += 1
        elif any(g[0] == action and g[1] == argument for g in gold):
            result["wrong_role"] += 1
        elif any(g[1] == argument and g[2] == role for g in gold):
            result["wrong_action"] += 1
        elif any(g[0] == action and overlaps(g[1], argument) for g in gold):
            result["argument_boundary"] += 1
        else:
            result["spurious"] += 1
    result["missed"] = len(gold - predicted)
    return result


def main() -> None:
    """Print and save the breakdown."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--long-chars", type=int, default=4000, help="length cut in chars")
    args = parser.parse_args()
    documents = {d.notice.doc_id: d for d in load_part(args.split, "validation")}
    rows = {r["doc_id"]: r for r in json.loads(args.predictions.read_text(encoding="utf-8"))}
    if rows.keys() != documents.keys():
        raise SystemExit("Prediction IDs differ from validation")
    spans, links = Counter(), Counter()
    by_group: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    label_sets = defaultdict(lambda: [set(), set()])
    role_sets = defaultdict(lambda: [set(), set()])
    for doc_id, document in documents.items():
        gold = gold_keys(document.annotation)
        row = rows[doc_id]
        predicted_spans = {tuple(s) for s in row["spans"]}
        predicted_links = single_role_links(
            (tuple(a), tuple(b), role) for a, b, role in row["links"]
        )
        spans += span_errors(gold.spans, predicted_spans)
        links += link_errors(gold.links, predicted_links)
        notice = document.notice
        length = "long" if len(notice.text) > args.long_chars else "short"
        for group in (f"source:{notice.source_type}", f"length:{length}"):
            for name, g, p in (
                ("span", gold.spans, predicted_spans),
                ("link", gold.links, predicted_links),
            ):
                by_group[group][f"{name}_gold"] |= {(doc_id, *x) for x in g}
                by_group[group][f"{name}_pred"] |= {(doc_id, *x) for x in p}
        for span in gold.spans:
            label_sets[span[2]][0].add((doc_id, *span))
        for span in predicted_spans:
            label_sets[span[2]][1].add((doc_id, *span))
        for link in gold.links:
            role_sets[link[2]][0].add((doc_id, *link))
        for link in predicted_links:
            role_sets[link[2]][1].add((doc_id, *link))
    report = {
        "documents": len(documents),
        "span_errors": dict(spans),
        "link_errors": dict(links),
        "span_by_label": {k: prf(*v) for k, v in sorted(label_sets.items())},
        "link_by_role": {k: prf(*v) for k, v in sorted(role_sets.items())},
        "groups": {
            group: {
                "documents": len({x[0] for x in sets["span_gold"]}),
                "span": prf(sets["span_gold"], sets["span_pred"]),
                "link": prf(sets["link_gold"], sets["link_pred"]),
            }
            for group, sets in sorted(by_group.items())
        },
        "length_cut_chars": args.long_chars,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
