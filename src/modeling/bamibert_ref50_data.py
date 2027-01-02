"""Load the sampled applicability pairs and grouped folds shared with LightGBM."""

import json
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import cast, get_args

from smartnotice.io import read_jsonl, verify_file_hashes
from smartnotice.labeling.applicability_snapshot import (
    _load_assignments,
    _load_partition,
    _verify_source,
)
from smartnotice.labeling.llm import json_sha256
from smartnotice.modeling.bamibert_data import BamiPair, _event_texts, _inventory, _profile_text
from smartnotice.schemas import Applicability, Profile

REF50_SAMPLE_SHA256 = "6c3fc620989820354d614f4bd95d29176533b2e0e543ac8c849eecf5df3447af"
REF50_FOLDS_SHA256 = "d8a1e4db1639567a04ccd24baef7e33719ed789ed2cdda4aaf2a682a4e52cb26"
REF50_PROFILES_SHA256 = "d180056bc81f82b9d5c71128b951c28d24707b0a693a66a4ddcbf19c1dc9a504"

_SPLITS = ("train", "validation")
_LABELS = get_args(Applicability)
_FILES = ("sample.jsonl", "profiles.jsonl", "pairs.jsonl", "folds.jsonl")


@dataclass(frozen=True)
class BamiRef50Data:
    """Keep cross-encoder inputs in sample order with fold and source provenance."""

    pairs: list[BamiPair] = field(repr=False)
    folds: dict[int, dict[str, int]]
    partitions: dict[str, str]
    source_types: dict[str, str]
    record: dict
    input_hashes: dict[str, dict[str, str]]


def _load_profiles(snapshot_dir: Path, record: dict) -> dict[str, str]:
    profiles = [
        Profile.model_validate(row).model_dump(mode="json")
        for row in read_jsonl(snapshot_dir / "profiles.jsonl")
    ]
    texts = {row["profile_id"]: _profile_text(row) for row in profiles}
    if (
        not profiles
        or "" in texts
        or len(profiles) != len(texts)
        or len(profiles) != record.get("profile_count")
        or json_sha256(profiles) != record.get("profile_set_sha256")
    ):
        raise ValueError("Sample profile bank disagrees with the snapshot record")
    return texts


def _load_sample(
    path: Path,
    events: dict[tuple[str, str], str],
    profiles: dict[str, str],
    assignments: dict[str, dict[str, str]],
    source_types: dict[str, str],
    profiles_per_event: int,
) -> list[BamiPair]:
    pairs = []
    seen = set()
    counts: Counter[tuple[str, str]] = Counter()
    fields = ("doc_id", "event_id", "profile_id")
    for number, row in enumerate(read_jsonl(path), 1):
        location = f"{path.name} line {number}"
        if not isinstance(row, dict) or any(
            not isinstance(row.get(name), str) or not row[name] for name in fields
        ):
            raise ValueError(f"{location} has invalid pair identifiers")
        doc_id, event_id, profile_id = (row[name] for name in fields)
        event = (doc_id, event_id)
        key = (doc_id, event_id, profile_id)
        if key in seen or event not in events or profile_id not in profiles:
            raise ValueError(f"{location} has a duplicate or unknown event/profile pair")
        assignment = assignments[doc_id]
        label = row.get("label")
        if (
            row.get("group_id") != assignment["group_id"]
            or row.get("split") != assignment["split"]
            or row.get("source_type") != source_types[doc_id]
            or label not in _LABELS
        ):
            raise ValueError(f"{location} disagrees with frozen group, split, source, or labels")
        pairs.append(
            BamiPair(
                doc_id=doc_id,
                event_id=event_id,
                profile_id=profile_id,
                group_id=assignment["group_id"],
                label=cast(Applicability, label),
                context=events[event],
                profile_text=profiles[profile_id],
            )
        )
        counts[event] += 1
        seen.add(key)
    if not pairs or counts.keys() != events.keys() or set(counts.values()) != {profiles_per_event}:
        raise ValueError("Sample must cover each eligible event with the recorded profile count")
    return pairs


def _load_folds(path: Path, pairs: list[BamiPair], expected: object) -> dict[int, dict[str, int]]:
    group_counts = Counter(pair.group_id for pair in pairs)
    folds: dict[int, dict[str, int]] = {}
    for number, row in enumerate(read_jsonl(path), 1):
        if not isinstance(row, dict):
            raise ValueError(f"{path.name} line {number} must contain a fold record")
        seed, group, fold = (row.get(name) for name in ("seed", "group_id", "fold"))
        if (
            type(seed) is not int
            or seed < 0
            or type(fold) is not int
            or fold < 0
            or not isinstance(group, str)
            or group not in group_counts
        ):
            raise ValueError(f"{path.name} line {number} has an invalid seed, group, or fold")
        membership = folds.setdefault(seed, {})
        if group in membership:
            raise ValueError(f"{path.name} line {number} repeats a group for seed {seed}")
        membership[group] = fold
    counts = {}
    for seed, membership in folds.items():
        if membership.keys() != group_counts.keys():
            raise ValueError(f"Fold assignments for seed {seed} must cover every sampled group")
        held_out: Counter[int] = Counter()
        for group, fold in membership.items():
            held_out[fold] += group_counts[group]
        if len(held_out) < 2 or set(held_out) != set(range(len(held_out))):
            raise ValueError(f"Fold IDs for seed {seed} must be consecutive starting at zero")
        counts[str(seed)] = [
            {
                "fold": fold,
                "fit_pairs": len(pairs) - held_out[fold],
                "held_out_pairs": held_out[fold],
            }
            for fold in sorted(held_out)
        ]
    if not folds or counts != expected:
        raise ValueError("Fold sizes disagree with the snapshot record")
    return folds


def load_ref50_data(release_dir: Path, snapshot_dir: Path) -> BamiRef50Data:
    """Join a verified reference sample with the prepared evidence and profile text.

    Preserve sample order and return seed-specific held-out fold assignments.
    Read only the train and validation portions of the release and take the
    silver labels from the checksum-verified sample. Raise ValueError if file
    hashes, sample membership, source spans, or the fold partition disagree.
    """
    record_bytes = (snapshot_dir / "record.json").read_bytes()
    record = json.loads(record_bytes)
    if not isinstance(record, dict) or record.get("label_origin") != "constraint_rule":
        raise ValueError("Expected a reference sample with constraint-rule labels")
    profile_count = record.get("profiles_per_event")
    if type(profile_count) is not int or profile_count < 1:
        raise ValueError("Reference sample requires a positive profiles_per_event")

    release_hashes = _verify_source(release_dir)
    if record.get("source_sha256") != {
        name: digest for name, digest in release_hashes.items() if name != "checksums.json"
    }:
        raise ValueError("Frozen release hashes disagree with the sample record")
    snapshot_hashes = verify_file_hashes(
        snapshot_dir, record.get("output_sha256"), _FILES, "Reference sample"
    )
    if snapshot_hashes["sample.jsonl"] != record.get(
        "reference_sample_sha256_from_report"
    ) or snapshot_hashes["folds.jsonl"] != record.get("d1_2b_folds_sha256_from_report"):
        raise ValueError("Sample or fold checksum differs from the reported run")

    assignments = _load_assignments(release_dir / "assignments.jsonl")
    profiles = _load_profiles(snapshot_dir, record)
    events = {}
    source_types = {}
    for split in _SPLITS:
        notices, annotations = _load_partition(release_dir / split, split, assignments)
        by_doc = {notice.doc_id: notice for notice in notices}
        source_types.update({notice.doc_id: notice.source_type for notice in notices})
        for annotation in annotations:
            doc_id = annotation.doc_id
            events.update(
                {
                    (doc_id, event_id): context
                    for event_id, (context, _) in _event_texts(by_doc[doc_id], annotation).items()
                }
            )

    pairs = _load_sample(
        snapshot_dir / "sample.jsonl", events, profiles, assignments, source_types, profile_count
    )
    partitions = {doc_id: assignments[doc_id]["split"] for doc_id, _ in events}
    inventories = record.get("splits")
    if not isinstance(inventories, dict):
        raise ValueError("Reference sample record requires split inventories")
    for split in (*_SPLITS, "pool"):
        subset = [pair for pair in pairs if split == "pool" or partitions[pair.doc_id] == split]
        inventory = _inventory(subset)
        inventory["pairs_by_source"] = dict(Counter(source_types[pair.doc_id] for pair in subset))
        if inventory != inventories.get(split):
            raise ValueError(f"Reference sample {split} inventory disagrees with its record")

    return BamiRef50Data(
        pairs=pairs,
        folds=_load_folds(snapshot_dir / "folds.jsonl", pairs, record.get("cross_validation")),
        partitions=partitions,
        source_types={doc_id: source_types[doc_id] for doc_id in partitions},
        record=record,
        input_hashes={
            "release": release_hashes,
            "snapshot": {"record.json": sha256(record_bytes).hexdigest(), **snapshot_hashes},
        },
    )
