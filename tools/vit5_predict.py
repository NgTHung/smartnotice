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
            unlabeled, tokenizer, settings.max_source, settings.overlap_sentences, settings.prefix
        )
        outputs, timing = generate(
            model,
            tokenizer,
            examples,
            max_source=settings.max_source,
            max_new_tokens=args.max_new_tokens,
            batch_size=args.batch,
            device=device,
            precision=args.precision,
            num_beams=args.beams,
        )
        predictions, stats = resolve_outputs(unlabeled, examples, outputs)
        rows = [scorer_row(doc_id, prediction) for doc_id, prediction in predictions.items()]
        target.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")
        summary = {
            "checkpoint": str(args.checkpoint),
            "part": part,
            "documents": len(unlabeled),
            "decoding": {"beams": args.beams, "max_new_tokens": args.max_new_tokens},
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
