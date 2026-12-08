"""Generate scorer rows from a saved ViT5 checkpoint without reading reference labels.

Reference labels never reach generation: every part, train and validation included, is
passed without annotations. Test and domain-test notices are loaded without labels, so
this tool can run on a training host that never receives reserved labels. Use it on
test and domain test only after the checkpoint and decoding settings are frozen on
validation. Predicting ``train`` gives the training-side score of the selected model.

With ``--latency``, each document is generated alone and the summary reports its
latency in milliseconds (median and 95th percentile), including window building,
generation, and post-processing.

    uv run --extra vit5 python tools/vit5_predict.py --split data/processed/<release> \
        --checkpoint <run>/checkpoint --output <run> --parts test domain_test
"""

import argparse
import json
import statistics
import time
from pathlib import Path

import torch
from smartnotice.modeling.vit5_data import load_part
from smartnotice.modeling.vit5_examples import build_examples, resolve_outputs
from smartnotice.modeling.vit5_format import scorer_row
from smartnotice.modeling.vit5_model import FormatConfig, generate, load_model, load_tokenizer

PARTS = ("train", "validation", "test", "domain_test")


def percentile(values: list[float], share: float) -> float:
    """Return the nearest-rank percentile of non-empty values."""
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, round(share * len(ordered)) - 1))]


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
    parser.add_argument("--latency", action="store_true", help="time each document alone")
    args = parser.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    settings = FormatConfig.load(args.checkpoint)
    tokenizer = load_tokenizer(args.checkpoint)
    model = load_model(args.checkpoint, device, tokenizer)
    args.output.mkdir(parents=True, exist_ok=True)
    options = {
        "max_source": settings.max_source,
        "max_new_tokens": args.max_new_tokens,
        "batch_size": args.batch,
        "device": device,
        "precision": args.precision,
        "num_beams": args.beams,
    }
    for part in args.parts:
        target = args.output / f"{part}-predictions.json"
        if target.exists():
            raise SystemExit(f"Refusing to overwrite {target}")
        if device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(device)
        documents = load_part(args.split, part)
        unlabeled = [type(d)(d.notice, d.group_id) for d in documents]
        latency_ms = []
        if args.latency:
            examples, outputs, seconds = [], [], 0.0
            limit = 0
            for document in unlabeled:
                started = time.perf_counter()
                own, _ = build_examples(
                    [document], tokenizer, settings.max_source, settings.overlap_sentences
                )
                generated, timing = generate(model, tokenizer, own, **options)
                resolve_outputs([document], own, generated)
                latency_ms.append((time.perf_counter() - started) * 1000)
                examples += own
                outputs += generated
                seconds += timing["seconds"]
                limit += timing["outputs_at_token_limit"]
            timing = {"seconds": seconds, "windows": len(examples), "outputs_at_token_limit": limit}
        else:
            examples, _ = build_examples(
                unlabeled, tokenizer, settings.max_source, settings.overlap_sentences
            )
            outputs, timing = generate(model, tokenizer, examples, **options)
        predictions, stats = resolve_outputs(unlabeled, examples, outputs)
        rows = [scorer_row(doc_id, prediction) for doc_id, prediction in predictions.items()]
        target.write_text(json.dumps(rows, ensure_ascii=False) + "\n", encoding="utf-8")
        (args.output / f"{part}-outputs.json").write_text(
            json.dumps(
                [
                    {
                        "doc_id": e.doc_id,
                        "first": e.window.first,
                        "stop": e.window.stop,
                        "output": o,
                    }
                    for e, o in zip(examples, outputs, strict=True)
                ],
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        summary = {
            "checkpoint": str(args.checkpoint),
            "part": part,
            "documents": len(unlabeled),
            "decoding": {"beams": args.beams, "max_new_tokens": args.max_new_tokens},
            "precision": args.precision,
            "device": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
            "parse": stats.as_dict(),
            "generation": timing,
        }
        if latency_ms:
            summary["latency_ms_per_document"] = {
                "p50": statistics.median(latency_ms),
                "p95": percentile(latency_ms, 0.95),
                "documents": len(latency_ms),
            }
        if device.type == "cuda":
            summary["peak_memory_gib"] = torch.cuda.max_memory_allocated(device) / 2**30
        (args.output / f"{part}-parse_stats.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(part, json.dumps(summary["parse"]), f"{timing['seconds']:.1f}s", flush=True)


if __name__ == "__main__":
    main()
