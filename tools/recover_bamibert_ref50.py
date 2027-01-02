"""Rebuild the 93,650-pair sample and folds used for the LightGBM comparison."""

import argparse
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

import numpy as np
from sklearn.model_selection import GroupKFold
from smartnotice.labeling.applicability_snapshot import (
    _load_assignments,
    _load_partition,
    _verify_source,
)
from smartnotice.labeling.llm import json_sha256
from smartnotice.labeling.pairs import build_pairs
from smartnotice.labeling.profiles import generate_profiles
from smartnotice.modeling.applicability_metrics import LABELS
from smartnotice.modeling.bamibert_ref50_data import (
    REF50_FOLDS_SHA256,
    REF50_PROFILES_SHA256,
    REF50_SAMPLE_SHA256,
    load_ref50_data,
)
from smartnotice.preprocessing.split import DEFAULT_SEED
from smartnotice.schemas import Annotation

_SPLITS = ("train", "validation")
_PAIR_FIELDS = ("doc_id", "event_id", "profile_id", "label")


def _hard_events(annotations: list[Annotation]) -> set[tuple[str, str]]:
    hard = set()
    for annotation in annotations:
        spans = {span.span_id for span in annotation.spans if span.label == "CONDITION"}
        spans.update(
            constraint.audience_span_id
            for constraint in annotation.audience_constraints
            if constraint.scope in ("listed", "outside_population")
        )
        for event in annotation.events:
            if any(argument.span_id in spans for argument in event.arguments):
                hard.add((annotation.doc_id, event.event_id))
    return hard


def _encode(rows: list[dict], newline: str = "\n") -> bytes:
    return "".join(
        json.dumps(row, ensure_ascii=False, default=str) + newline for row in rows
    ).encode("utf-8")


def _inventory(rows: list[dict]) -> dict:
    counts = Counter(row["label"] for row in rows)
    return {
        "documents": len({row["doc_id"] for row in rows}),
        "groups": len({row["group_id"] for row in rows}),
        "events": len({(row["doc_id"], row["event_id"]) for row in rows}),
        "pairs": len(rows),
        "pairs_by_source": dict(Counter(row["source_type"] for row in rows)),
        "labels": {label: counts[label] for label in LABELS},
    }


def _make_folds(sample: list[dict]) -> tuple[list[dict], dict]:
    groups = np.array([row["group_id"] for row in sample])
    rows = []
    sizes = {}
    for seed in (42, 43, 44):
        splitter = GroupKFold(n_splits=5, shuffle=True, random_state=seed)
        held_out = list(splitter.split(groups, groups=groups))
        membership = {
            group: fold
            for fold, (_, held) in enumerate(held_out)
            for group in np.unique(groups[held]).tolist()
        }
        rows.extend(
            {"seed": seed, "group_id": group, "fold": membership[group]}
            for group in sorted(membership)
        )
        sizes[str(seed)] = [
            {"fold": fold, "fit_pairs": len(train), "held_out_pairs": len(held)}
            for fold, (train, held) in enumerate(held_out)
        ]
    return rows, sizes


def recover_ref50(release: Path, output: Path) -> None:
    """Validate the grouped release and write the checksum-verified ref50 snapshot.

    Load only the train and validation annotations and notices. Raise ValueError
    when the release yields different profiles, sample rows, or fold definitions.
    """
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Reference snapshot already exists: {output}")
    if output.resolve().is_relative_to(release.resolve()):
        raise ValueError("Reference snapshot must be outside the frozen release")
    source_hashes = _verify_source(release)
    del source_hashes["checksums.json"]
    assignments = _load_assignments(release / "assignments.jsonl")
    notices, annotations = [], []
    for split in _SPLITS:
        split_notices, split_annotations = _load_partition(release / split, split, assignments)
        notices.extend(split_notices)
        annotations.extend(split_annotations)
    sources = {notice.doc_id: notice.source_type for notice in notices}
    constraints = [c for annotation in annotations for c in annotation.audience_constraints]
    profiles = generate_profiles(constraints, DEFAULT_SEED)
    profile_rows = [profile.model_dump(mode="json") for profile in profiles]
    profile_hash = json_sha256(profile_rows)
    if profile_hash != REF50_PROFILES_SHA256:
        raise ValueError("Profile bank disagrees with the v3.3 experiment")
    grouped = defaultdict(list)
    for pair in build_pairs(notices, annotations, profiles):
        grouped[pair["doc_id"], pair["event_id"]].append(pair)
    sample, selected = [], []
    hard = _hard_events(annotations)
    rng = Random(DEFAULT_SEED)
    for key, rows in sorted(grouped.items()):
        doc_id, _ = key
        order = sorted(rows, key=lambda row: row["profile_id"])
        picked = sorted(rng.sample(order, 50), key=lambda row: row["profile_id"])
        selected.extend(picked)
        for pair in picked:
            sample.append(
                {field: pair[field] for field in _PAIR_FIELDS}
                | {"source_type": sources[doc_id], "hard_event": key in hard}
                | {field: assignments[doc_id][field] for field in ("group_id", "split")}
            )
    del grouped
    folds, sizes = _make_folds(sample)
    files = {
        "sample.jsonl": _encode(sample, "\r\n"),
        "profiles.jsonl": _encode(profile_rows),
        "pairs.jsonl": _encode(selected),
        "folds.jsonl": _encode(folds, "\r\n"),
    }
    hashes = {name: sha256(content).hexdigest() for name, content in files.items()}
    if (
        len(sample) != 93_650
        or hashes["sample.jsonl"] != REF50_SAMPLE_SHA256
        or hashes["folds.jsonl"] != REF50_FOLDS_SHA256
    ):
        raise ValueError("Reconstructed sample or folds disagree with the v3.3 experiment")
    record = {
        "release": release.as_posix(),
        "source_sha256": source_hashes,
        "label_origin": "constraint_rule",
        "profile_count": len(profiles),
        "profiles_per_event": 50,
        "profile_set_sha256": profile_hash,
        "sampling_seed": DEFAULT_SEED,
        "sampling_commit": "ede0cd3",
        "lightgbm_training_commit": "df97d90",
        "reference_sample_sha256_from_report": REF50_SAMPLE_SHA256,
        "d1_2b_folds_sha256_from_report": REF50_FOLDS_SHA256,
        "splits": {
            split: _inventory([row for row in sample if row["split"] == split]) for split in _SPLITS
        }
        | {"pool": _inventory(sample)},
        "cross_validation": sizes,
        "output_sha256": hashes,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ref50-", dir=output.parent) as temporary:
        staged = Path(temporary) / "snapshot"
        staged.mkdir()
        for name, content in files.items():
            (staged / name).write_bytes(content)
        (staged / "record.json").write_text(
            json.dumps(record, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        load_ref50_data(release, staged)
        staged.rename(output)


def main() -> None:
    """Parse the input release and destination of the local ref50 snapshot."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    recover_ref50(args.split_dir, args.output)


if __name__ == "__main__":
    main()
