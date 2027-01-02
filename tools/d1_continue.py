"""Continue a recorded D1 LoRA fold for one epoch and measure the same dev pairs."""

import argparse
import json
from pathlib import Path

import d1_finetune as ft
import numpy as np
import torch


def _pairs(rows):
    pairs = {(r["doc_id"], r["event_id"], r["profile_id"]): r["label"] for r in rows}
    if len(pairs) != len(rows):
        raise ValueError("Duplicate validation pair")
    return pairs


def _metrics(rows):
    scores = np.asarray([r["scores"] for r in rows], dtype=np.float64)
    if not np.isfinite(scores).all():
        raise ValueError("Validation option scores must be finite")
    gold = np.asarray([ft.LABELS.index(r["label"]) for r in rows])
    loss = np.logaddexp.reduce(scores, axis=1) - scores[np.arange(len(gold)), gold]
    return {
        "pairs": len(rows),
        "accuracy": float((scores.argmax(axis=1) == gold).mean()),
        "cross_entropy": float(loss.mean()),
        "macro_f1": ft.metrics([r["label"] for r in rows], ft.probabilities(rows, 1.0))["macro_f1"],
    }


def _load_adapter(model, path):
    adapter = torch.load(path, map_location="cpu", weights_only=True)
    expected = {name: p.shape for name, p in model.named_parameters() if p.requires_grad}
    if {name: t.shape for name, t in adapter.items()} != expected:
        raise ValueError("Adapter names or shapes differ from the trainable LoRA parameters")
    model.load_state_dict(adapter, strict=False)


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("split-dir", "sample-dir", "folds", "prior-run", "output-dir"):
        parser.add_argument("--" + field, required=True, type=Path)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--limit-events", type=int)
    cli = parser.parse_args()
    if not (0 < cli.lr < float("inf")) or (cli.limit_events is not None and cli.limit_events < 1):
        parser.error("learning rate and any event limit must be positive")
    prior = json.loads((cli.prior_run / "record.json").read_text(encoding="utf-8"))
    if (
        (prior["model"], prior["revision"]) != (ft.MODEL_ID, ft.REVISION)
        or prior["args"]["epochs"] != 1
        or prior["args"]["limit_events"] is not None
        or prior["label_origin"] != "constraint_rule"
    ):
        raise ValueError("Expected a completed one-epoch D1 run on the full silver-label fold")

    args = argparse.Namespace(**(prior["args"] | vars(cli) | {"no_flash": True}))
    adapter = cli.prior_run / "adapter.pt"
    events, provenance = ft.load_events(args)
    if any(prior[name] != value for name, value in provenance.items()):
        raise ValueError("The copied dataset does not match the recorded run")
    if ft.file_sha256(args.folds) != prior["folds_sha256"]:
        raise ValueError("Fold assignments do not match the recorded run")

    parts = ft.assign(events, args)
    for name in ("train", "dev"):
        if not parts[name]:
            raise ValueError(f"No events in {name} split")
        if not cli.limit_events and len(parts[name]) != prior["counts"][name]["events"]:
            raise ValueError(f"{name} event count differs from the original run")
    expected = {
        (e["doc_id"], e["event_id"], pid): label
        for e in parts["dev"]
        for pid, label in zip(e["profile_ids"], e["labels"], strict=True)
    }
    original = _pairs(ft.read_jsonl(cli.prior_run / "trained_dev.jsonl"))
    reference = {key: original[key] for key in expected} if cli.limit_events else original
    if reference != expected:
        raise ValueError("Validation pairs or silver labels differ from epoch 1")

    out = cli.output_dir
    record = {
        "model": ft.MODEL_ID,
        "revision": ft.REVISION,
        "label_origin": prior["label_origin"],
        "fold": args.fold,
        "seed": args.seed,
        "warm_start_lr": args.lr,
        "optimizer": "fresh AdamW",
        "start_adapter_sha256": ft.file_sha256(adapter),
        "folds_sha256": prior["folds_sha256"],
        "prior_run_record_sha256": ft.file_sha256(cli.prior_run / "record.json"),
        "trainer_sha256": ft.file_sha256(Path(ft.__file__)),
        "continuation_sha256": ft.file_sha256(Path(__file__)),
        "environment_lock_sha256": ft.file_sha256(Path("uv.lock")),
        "precision": "FP16 backbone with FP32 trainable LoRA weights",
        "torch": str(torch.__version__),
        "cuda": torch.version.cuda,
        "gpu": torch.cuda.get_device_name(0),
        "event_limit": cli.limit_events,
        **provenance,
    }
    out.mkdir(parents=True, exist_ok=True)
    config = out / "config.json"
    if config.exists():
        if json.loads(config.read_text(encoding="utf-8")) != record:
            raise ValueError("Output directory belongs to a different run")
    elif any(out.iterdir()):
        raise ValueError("Output directory already has unrelated files")
    else:
        ft.write_json(config, record)

    torch.manual_seed(args.seed)
    torch.cuda.set_per_process_memory_fraction(args.memory_fraction)
    model, engine, option_ids, _ = ft.load_model(args, fp16=True)
    _load_adapter(model, adapter)
    before = ft.score_events(
        engine, option_ids, parts["dev"], out / "epoch1_dev.jsonl", args.score_budget
    )
    if _pairs(before) != expected:
        raise ValueError("Epoch 1 validation pairs differ")
    print(json.dumps({"epoch": 1, **_metrics(before)}), flush=True)
    if not (out / "adapter.pt").exists():
        record["training"] = ft.train(
            model, engine, option_ids, parts["train"], args, fp16=True, completed_epochs=1
        )
    _load_adapter(model, out / "adapter.pt")
    after = ft.score_events(
        engine, option_ids, parts["dev"], out / "epoch2_dev.jsonl", args.score_budget
    )
    if _pairs(after) != expected:
        raise ValueError("Epoch 2 validation pairs differ")
    record["validation"] = {"epoch1": _metrics(before), "epoch2": _metrics(after)}
    ft.write_json(out / "record.json", record)
    print(json.dumps(record["validation"]), flush=True)


if __name__ == "__main__":
    _main()
