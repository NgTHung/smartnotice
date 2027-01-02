"""Pool the LoRA folds and compare them with the frozen head, base d1, and LightGBM.

Reads the per-fold outputs of ``d1_finetune.py`` and the ``d1_frozen_head.py``
run of the same mode; nothing is trained or scored here. Each fold's LoRA scores
use that fold's own dev-fitted temperature. Ranges come from resampling whole
evaluation groups. Labels are rule-derived silver labels (``constraint_rule``).

    uv run --extra ml --extra decision-train python tools/d1_compare_folds.py --mode human
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import d1_finetune as ft
import d1_frozen_head as fh
import numpy as np
from smartnotice.io import read_jsonl
from smartnotice.preprocessing.split import DEFAULT_SEED

ROOT = Path("reports/generated/d1-finetune")
SAME = ("script_sha256", "uv_lock_sha256", "sample_sha256", "folds_sha256", "revision", "mode")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("human", "none"), required=True)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    out = ROOT / f"five-folds-{args.mode}"
    out.mkdir(exist_ok=True)
    args.lightgbm_run = ft.DEFAULT_RUNS / f"2026-11-26-lightgbm-{args.mode}-ref50"
    records = {
        f: json.loads((ROOT / f"fold{f}-{args.mode}/record.json").read_text(encoding="utf-8"))
        for f in fh.FOLDS
    }
    for name in SAME:
        if len({r[name] for r in records.values()}) != 1:
            raise ValueError(f"folds were not run with the same {name}")

    frozen = read_jsonl(ROOT / f"frozen-head-{args.mode}/head_test.jsonl")
    frozen_of = {fh.key_of(r): r for r in frozen}
    rows, blocks = [], {"lora": [], "base": [], "head": [], "lightgbm": []}
    for f in fh.FOLDS:
        folder = ROOT / f"fold{f}-{args.mode}"
        results = records[f]["results"]
        trained = read_jsonl(folder / "trained_test.jsonl")
        base = {fh.key_of(r): r for r in read_jsonl(folder / "base_test.jsonl")}
        keys = [fh.key_of(r) for r in trained]
        ns = argparse.Namespace(**vars(args), fold=f)
        lgbm = ft.lightgbm_rows(ns, keys)
        for r, k in zip(trained, keys, strict=True):
            if frozen_of[k]["fold"] != f or frozen_of[k]["label"] != r["label"]:
                raise ValueError(f"fold or label mismatch for {k}")
            rows.append({**r, "group_id": frozen_of[k]["group_id"], "fold": f})
        t = {p: results[p]["dev_fitted"]["temperature"] for p in ("trained", "base")}
        blocks["lora"].append(ft.probabilities(trained, t["trained"]))
        blocks["base"].append(ft.probabilities([base[k] for k in keys], t["base"]))
        head_rows = [frozen_of[k] for k in keys]
        blocks["head"].append(ft.probabilities(head_rows, head_rows[0]["temperature"]))
        blocks["lightgbm"].append(np.array([lgbm[k] for k in keys]))
    if len({fh.key_of(r) for r in rows}) != len(rows) or len(rows) != len(frozen):
        raise ValueError("pooled folds do not cover each pair exactly once")
    probs = {name: np.concatenate(b) for name, b in blocks.items()}
    labels: dict = {}
    for r in rows:
        labels.setdefault((r["doc_id"], r["event_id"]), set()).add(r["label"])
    dependent = {k for k, v in labels.items() if len(v) > 1}
    fold_of = np.array([r["fold"] for r in rows])

    def segments(mask=None):
        mask = np.ones(len(rows), dtype=bool) if mask is None else mask
        kept = [r for r, m in zip(rows, mask, strict=True) if m]
        return {n: ft.segments(kept, p[mask], dependent) for n, p in probs.items()}

    groups = [r["group_id"] for r in rows]
    groups_by_fold = {
        f: {g for g, x in zip(groups, fold_of, strict=True) if x == f} for f in fh.FOLDS
    }
    if len(set(groups)) != sum(len(g) for g in groups_by_fold.values()):
        raise ValueError("an evaluation group appears in more than one fold")
    pairs = [("lora", "lightgbm"), ("lora", "head"), ("lora", "base")]
    results = {
        "pooled": segments(),
        "per_fold": {str(f): segments(fold_of == f) for f in fh.FOLDS},
        "pooled_differences": fh.compare(rows, probs, pairs, dependent, args.seed),
        # LoRA lead without fold 0, the fold seen before the decision to run the others.
        "folds_1_to_4_differences": fh.compare(
            [r for r in rows if r["fold"] != 0],
            {n: p[fold_of != 0] for n, p in probs.items()},
            pairs,
            dependent,
            args.seed,
        ),
    }
    record = {
        "created_at": datetime.now(UTC).isoformat(),
        "mode": args.mode,
        "seed": args.seed,
        "label_origin": "constraint_rule",
        "counts": {
            "pairs": len(rows),
            "events": len(labels),
            "groups": len(set(groups)),
            "profile_dependent_events": len(dependent),
        },
        "shared": {name: records[0][name] for name in SAME},
        "fold_inputs_sha256": {
            f"fold{f}": ft.file_sha256(ROOT / f"fold{f}-{args.mode}/trained_test.jsonl")
            for f in fh.FOLDS
        },
        "frozen_head_sha256": ft.file_sha256(ROOT / f"frozen-head-{args.mode}/head_test.jsonl"),
        "lightgbm_sha256": ft.file_sha256(args.lightgbm_run / "oof_predictions.jsonl"),
        "script_sha256": ft.file_sha256(Path(__file__)),
        "resamples": 2000,
        **ft.git_state(),
        "results": results,
    }
    ft.write_json(out / "record.json", record)
    ft.write_json(out / "metrics.json", results)


if __name__ == "__main__":
    main()
