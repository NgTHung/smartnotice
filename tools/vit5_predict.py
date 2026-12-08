"""Generate scorer rows from a saved ViT5 checkpoint without reading reference labels.

Test and domain-test notices are loaded without annotations, so this tool can run on a
training host that never receives reserved labels. Use it on test and domain test only
after the checkpoint and decoding settings are frozen on validation.

    uv run --extra vit5 python tools/vit5_predict.py --split data/processed/<release> \
        --checkpoint <run>/checkpoint --output <run> --parts test domain_test
"""

import argparse
import json
from pathlib import Path

import torch
from smartnotice.modeling.vit5_data import load_part
from smartnotice.modeling.vit5_examples import build_examples, resolve_outputs
from smartnotice.modeling.vit5_format import scorer_row
from smartnotice.modeling.vit5_model import FormatConfig, generate, load_model, load_tokenizer

PARTS = ("validation", "test", "domain_test")


def write_confidence(path: Path, predictions: dict) -> None:
    """Write per-document span and link confidences next to the scorer rows."""
    rows = {}
    for doc_id, prediction in predictions.items():
        score = prediction.confidence
        rows[doc_id] = {
            "spans": sorted([*span, score.get(span)] for span in prediction.spans),
            "links": sorted(
                [list(a), list(b), role, score.get((a, b, role))] for a, b, role in prediction.links
            ),
        }
    path.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    """Write ``<part>-predictions.json`` and ``<part>-parse_stats.json`` for each part."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--parts", nargs="+", choices=PARTS, default=["validation"])
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--max-new-tokens", type=int, default=1024)
    parser.add_argument("--beams", type=int, default=1)
    parser.add_argument("--precision", default="fp32")
    parser.add_argument("--constrained", action="store_true", help="quotes copy window text")
    parser.add_argument(
        "--confidence", action="store_true", help="also write per-span and per-link confidence"
    )
    parser.add_argument("--repeat", default="off", choices=("off", "stop", "ban"))
    parser.add_argument("--tag", default="", help="suffix that keeps decoding variants apart")
    args = parser.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    settings = FormatConfig.load(args.checkpoint)
    tokenizer = load_tokenizer(args.checkpoint)
    model = load_model(args.checkpoint, device)
    args.output.mkdir(parents=True, exist_ok=True)
    for part in args.parts:
        stem = f"{part}{args.tag}"
        target = args.output / f"{stem}-predictions.json"
        if target.exists():
            raise SystemExit(f"Refusing to overwrite {target}")
        documents = load_part(args.split, part)
        # Reference labels never reach generation, even for validation.
        unlabeled = [type(d)(d.notice, d.group_id) for d in documents]
        examples, _ = build_examples(
            unlabeled,
            tokenizer,
            settings.max_source,
            settings.overlap_sentences,
            settings.prefix,
            settings.header_tokens,
        )
        outputs, timing, confidences = generate(
            model,
            tokenizer,
            examples,
            max_source=settings.max_source,
            max_new_tokens=args.max_new_tokens,
            batch_size=args.batch,
            device=device,
            precision=args.precision,
            num_beams=args.beams,
            constrained=args.constrained,
            prefix=settings.prefix,
            with_confidence=args.confidence,
            repeat_mode=args.repeat,
        )
        predictions, stats = resolve_outputs(unlabeled, examples, outputs, confidences)
        rows = [scorer_row(doc_id, prediction) for doc_id, prediction in predictions.items()]
        target.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.confidence:
            write_confidence(args.output / f"{stem}-confidence.json", predictions)
        summary = {
            "checkpoint": str(args.checkpoint),
            "part": part,
            "documents": len(unlabeled),
            "decoding": {
                "beams": args.beams,
                "max_new_tokens": args.max_new_tokens,
                "constrained": args.constrained,
                "confidence": args.confidence,
                "repeat": args.repeat,
            },
            "precision": args.precision,
            "parse": stats.as_dict(),
            "generation": timing,
        }
        (args.output / f"{stem}-parse_stats.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(part, json.dumps(summary["parse"]), f"{timing['seconds']:.1f}s", flush=True)


if __name__ == "__main__":
    main()
