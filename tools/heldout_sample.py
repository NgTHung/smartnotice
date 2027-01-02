"""Build the held-out applicability sample and the final-fit calibration groups.

Held-out sample: every test and domain_test event paired with 50 seeded
profiles, drawn exactly as the train/validation reference sample was
(``select_reference``), with silver labels from the constraint rule. The
profiles are the reference sample's 397 profiles, reused unchanged so no
held-out constraint shapes the profile set.

Reference annotations for test and domain_test come from the split's
``reference_only_do_not_train_on_test/`` folder: machine-assisted annotations,
not independent gold. Using them as the held-out reference is a team decision
recorded on 2026-12-08 that departs from the split README; the record says so.

Calibration groups: the seeded 10% of train/validation groups that the final
refits hold back to fit the softmax temperature, drawn as
``tools/d1_final.py`` draws them.

    uv run --extra ml python tools/heldout_sample.py

Outputs hold IDs, labels, and profile fields, never notice text.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from random import Random

from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.llm import json_sha256
from smartnotice.labeling.pairs import build_pairs
from smartnotice.labeling.validation import validate_annotation
from smartnotice.modeling.decision_reference import select_reference
from smartnotice.preprocessing.split import DEFAULT_SEED
from smartnotice.schemas import Annotation, Notice, Profile

DEFAULT_SPLIT = Path("data/annotations/split_65_15_20_v3_3_2026-11-15")
DEFAULT_REFERENCE = Path("data/raw/decision/d1.2-ultra-v2-50profiles-2026-11-26")
DEFAULT_OUTPUT = Path("data/raw/decision/heldout-ref50-2026-12-08")
HELD_OUT = ("test", "domain_test")
LABEL_SOURCE = "reference_only_do_not_train_on_test/annotations.jsonl"


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: dict) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def git_state() -> dict:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], encoding="utf-8").strip()
    return {"git_commit": commit, "git_dirty": bool(dirty)}


def calibration_groups(reference_rows: list[dict], seed: int, share: float) -> list[str]:
    """The groups ``d1_final.split_pool`` holds back from the same reference sample."""
    groups = sorted({r["group_id"] for r in reference_rows})
    return sorted(Random(seed).sample(groups, round(len(groups) * share)))


def held_out_rows(
    split: str,
    split_dir: Path,
    annotations: dict[str, Annotation],
    assignments: dict[str, dict],
    profiles: list[Profile],
    seed: int,
    per_event: int,
) -> list[dict]:
    """One split's sampled pairs, validated against the prepared notice text."""
    notices = [Notice.model_validate(r) for r in read_jsonl(split_dir / split / "notices.jsonl")]
    chosen = []
    for notice in notices:
        if assignments[notice.doc_id]["split"] != split:
            raise ValueError(f"document {notice.doc_id} is not assigned to {split}")
        if notice.doc_id not in annotations:
            raise ValueError(f"document {notice.doc_id} has no reference annotation")
        validate_annotation(annotations[notice.doc_id], notice)
        chosen.append(annotations[notice.doc_id])
    pairs = build_pairs(notices, chosen, profiles)
    sources = {n.doc_id: n.source_type for n in notices}
    rows = select_reference(pairs, chosen, sources, profiles_per_event=per_event, seed=seed)
    for row in rows:
        row |= {"group_id": assignments[row["doc_id"]]["group_id"], "split": split}
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split-dir", type=Path, default=DEFAULT_SPLIT)
    parser.add_argument("--reference-sample", type=Path, default=DEFAULT_REFERENCE)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--profiles-per-event", type=int, default=50)
    parser.add_argument("--calibration-share", type=float, default=0.1)
    args = parser.parse_args()

    reference_record = json.loads(
        (args.reference_sample / "sample.record.json").read_text(encoding="utf-8")
    )
    profiles = [
        Profile.model_validate(r) for r in read_jsonl(args.reference_sample / "profiles.jsonl")
    ]
    profile_sha = json_sha256([p.model_dump(mode="json") for p in profiles])
    if profile_sha != reference_record["profile_set_sha256"]:
        raise ValueError("profiles.jsonl does not match the reference sample record")
    if args.profiles_per_event != reference_record["profiles_per_event"]:
        raise ValueError("profiles per event must match the reference sample")
    assignments = {r["doc_id"]: r for r in read_jsonl(args.split_dir / "assignments.jsonl")}
    annotations = {
        a.doc_id: a
        for a in (Annotation.model_validate(r) for r in read_jsonl(args.split_dir / LABEL_SOURCE))
    }

    rows = []
    for split in HELD_OUT:
        rows += held_out_rows(
            split,
            args.split_dir,
            annotations,
            assignments,
            profiles,
            args.seed,
            args.profiles_per_event,
        )
    reference_rows = read_jsonl(args.reference_sample / "sample.jsonl")
    overlap = {r["group_id"] for r in rows} & {r["group_id"] for r in reference_rows}
    if overlap:
        raise ValueError(f"{len(overlap)} groups appear in both held-out and training samples")
    calibration = calibration_groups(reference_rows, args.seed, args.calibration_share)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(args.output_dir / "sample.jsonl", rows)
    write_jsonl(args.output_dir / "profiles.jsonl", [p.model_dump(mode="json") for p in profiles])
    inputs = {
        f"{split}/notices.jsonl": file_sha256(args.split_dir / split / "notices.jsonl")
        for split in HELD_OUT
    } | {
        LABEL_SOURCE: file_sha256(args.split_dir / LABEL_SOURCE),
        "assignments.jsonl": file_sha256(args.split_dir / "assignments.jsonl"),
        "reference sample.jsonl": file_sha256(args.reference_sample / "sample.jsonl"),
    }
    summary = {
        split: {
            "documents": len({r["doc_id"] for r in rows if r["split"] == split}),
            "events": len({(r["doc_id"], r["event_id"]) for r in rows if r["split"] == split}),
            "groups": len({r["group_id"] for r in rows if r["split"] == split}),
            "pairs": sum(r["split"] == split for r in rows),
            "labels": dict(Counter(r["label"] for r in rows if r["split"] == split)),
            "labels_by_source": dict(
                Counter(f"{r['source_type']}/{r['label']}" for r in rows if r["split"] == split)
            ),
        }
        for split in HELD_OUT
    }
    write_json(
        args.output_dir / "sample.record.json",
        {
            "created_at": datetime.now(UTC).isoformat(),
            "split_dir": args.split_dir.as_posix(),
            "label_source": LABEL_SOURCE,
            "label_origin": "constraint_rule on machine-assisted reference annotations",
            "label_note": (
                "Held-out references are machine-assisted, not independent gold. Team "
                "decision of 2026-12-08; departs from the split README, which keeps this "
                "folder out of model inputs until double annotation and adjudication."
            ),
            "design": "reference",
            "seed": args.seed,
            "profiles_per_event": args.profiles_per_event,
            "audience_policy": "missing audiences stay UNCLEAR",
            "profile_count": len(profiles),
            "profile_set_sha256": profile_sha,
            "inputs_sha256": inputs,
            "sample_sha256": file_sha256(args.output_dir / "sample.jsonl"),
            "splits": summary,
            "script_sha256": file_sha256(Path(__file__)),
            **git_state(),
        },
    )
    write_json(
        args.output_dir / "calibration_groups.json",
        {
            "created_at": datetime.now(UTC).isoformat(),
            "purpose": "groups held back from final train/validation refits to fit temperature",
            "method": (
                "sorted reference-sample group_ids; Random(seed).sample(groups, round(n * share))"
            ),
            "seed": args.seed,
            "share": args.calibration_share,
            "reference_sample_sha256": inputs["reference sample.jsonl"],
            "pool_groups": len({r["group_id"] for r in reference_rows}),
            "groups": calibration,
            "events": len(
                {
                    (r["doc_id"], r["event_id"])
                    for r in reference_rows
                    if r["group_id"] in calibration
                }
            ),
            "pairs": sum(r["group_id"] in calibration for r in reference_rows),
        },
    )
    print(json.dumps(summary, indent=1))
    print(f"calibration groups: {len(calibration)}")


if __name__ == "__main__":
    main()
