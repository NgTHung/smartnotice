"""Choose ViT5 confidence thresholds on validation, or apply frozen thresholds to a part.

Reads ``<stem>-confidence.json`` written by ``vit5_predict.py --confidence``.

Select on validation (labels are read only for validation):

    uv run --extra vit5 python tools/vit5_threshold.py select --split <release> \
        --input <run>/validation-confidence.json --output <run>/thresholds.json

Apply frozen thresholds to any part, writing scorer rows to a new directory:

    uv run --extra vit5 python tools/vit5_threshold.py apply \
        --input <run>/test-confidence.json --thresholds <run>/thresholds.json \
        --output <run>/filtered/test-predictions.json

Selection maximizes validation link micro-F1, then span micro-F1; ties keep the lower
thresholds (more recall).
"""

import argparse
import json
from pathlib import Path

from smartnotice.modeling.vit5_data import load_part
from smartnotice.modeling.vit5_examples import exact_scores
from smartnotice.modeling.vit5_format import Prediction, filter_by_confidence, scorer_row

GRID = [round(0.05 * step, 2) for step in range(20)]


def read_predictions(path: Path) -> dict[str, Prediction]:
    """Rebuild predictions with confidences from a confidence file."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    predictions = {}
    for doc_id, row in rows.items():
        prediction = Prediction()
        for start, end, label, value in row["spans"]:
            key = (start, end, label)
            prediction.spans.add(key)
            prediction.note(key, value)
        for action, argument, role, value in row["links"]:
            key = (tuple(action), tuple(argument), role)
            prediction.links.add(key)
            prediction.note(key, value)
        predictions[doc_id] = prediction
    return predictions


def write(path: Path, value) -> None:
    """Write UTF-8 JSON, refusing to overwrite."""
    if path.exists():
        raise SystemExit(f"Refusing to overwrite {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def select(args) -> None:
    """Grid-search span and link thresholds on validation."""
    documents = load_part(args.split, "validation")
    predictions = read_predictions(args.input)
    trials = []
    for span_min in GRID:
        for link_min in GRID:
            kept = {k: filter_by_confidence(p, span_min, link_min) for k, p in predictions.items()}
            scores = exact_scores(documents, kept)
            trials.append((scores["link"]["f1"], scores["span"]["f1"], -span_min, -link_min))
    link_f1, span_f1, span_min, link_min = max(trials)
    unfiltered = exact_scores(documents, predictions)
    write(
        args.output,
        {
            "source": str(args.input),
            "criterion": "validation link micro-F1, then span micro-F1, then lower thresholds",
            "span_min": -span_min,
            "link_min": -link_min,
            "validation_link_f1": link_f1,
            "validation_span_f1": span_f1,
            "unfiltered_validation": unfiltered,
            "grid": GRID,
        },
    )
    print(f"span_min {-span_min} link_min {-link_min} link {link_f1:.4f} span {span_f1:.4f}")


def apply(args) -> None:
    """Filter a part with frozen thresholds and write scorer rows."""
    chosen = json.loads(args.thresholds.read_text(encoding="utf-8"))
    predictions = read_predictions(args.input)
    rows = [
        scorer_row(doc_id, filter_by_confidence(p, chosen["span_min"], chosen["link_min"]))
        for doc_id, p in predictions.items()
    ]
    write(args.output, rows)


def main() -> None:
    """Dispatch the select and apply commands."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    chooser = commands.add_parser("select")
    chooser.add_argument("--split", type=Path, required=True)
    chooser.add_argument("--input", type=Path, required=True)
    chooser.add_argument("--output", type=Path, required=True)
    applier = commands.add_parser("apply")
    applier.add_argument("--input", type=Path, required=True)
    applier.add_argument("--thresholds", type=Path, required=True)
    applier.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    select(args) if args.command == "select" else apply(args)


if __name__ == "__main__":
    main()
