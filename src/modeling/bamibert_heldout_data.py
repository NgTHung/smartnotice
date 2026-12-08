"""Join a frozen held-out sample to curated evidence for a single scoring pass."""

import json
from collections import Counter
from pathlib import Path

from smartnotice.io import file_sha256, read_jsonl, verify_file_hashes
from smartnotice.labeling.applicability_snapshot import _load_assignments
from smartnotice.modeling.bamibert_data import BamiPair, _event_texts, _inventory
from smartnotice.modeling.bamibert_ref50_data import (
    REF50_PROFILES_SHA256,
    REF50_SAMPLE_SHA256,
    _load_profiles,
    _load_sample,
)
from smartnotice.schemas import Annotation, Notice

_PARTS = ("test", "domain_test")
_REFERENCE = "reference_only_do_not_train_on_test/annotations.jsonl"
_SAMPLE_SHA256 = "6ba4a589e0402d7b159c71cbe7f45e5ada90a587e4cce820e8c8658884c1ad07"


def load_heldout_pairs(
    release: Path, heldout: Path, assignments_sha256: str
) -> tuple[list[BamiPair], dict[str, str], dict[str, str]]:
    """Return the exact 37,850 pairs in sample order, split map, and input hashes.

    Validate evidence offsets and keep labels from the frozen sample. This
    function reads held-out text and must run only after the decision is frozen.
    """
    manifest = heldout / "sample.record.json"
    record = json.loads(manifest.read_bytes())
    hashes = verify_file_hashes(
        release,
        record["inputs_sha256"],
        ("assignments.jsonl", _REFERENCE, *(f"{split}/notices.jsonl" for split in _PARTS)),
        "Held-out release",
    )
    sample = heldout / "sample.jsonl"
    if (
        file_sha256(sample) != _SAMPLE_SHA256
        or record["sample_sha256"] != _SAMPLE_SHA256
        or record["inputs_sha256"]["reference sample.jsonl"] != REF50_SAMPLE_SHA256
        or record["profile_set_sha256"] != REF50_PROFILES_SHA256
        or record["profiles_per_event"] != 50
        or hashes["assignments.jsonl"] != assignments_sha256
    ):
        raise ValueError("Held-out sample disagrees with the frozen development comparison")

    assignments = _load_assignments(release / "assignments.jsonl")
    expected = {
        doc_id: row["split"] for doc_id, row in assignments.items() if row["split"] in _PARTS
    }
    notices = {}
    for split in _PARTS:
        for row in read_jsonl(release / split / "notices.jsonl"):
            notice = Notice.model_validate(row)
            if expected.get(notice.doc_id) != split or notice.doc_id in notices or notice.synthetic:
                raise ValueError(f"Unexpected held-out notice {notice.doc_id}")
            notices[notice.doc_id] = notice
    if notices.keys() != expected.keys():
        raise ValueError("Held-out notices do not cover the frozen split")

    events = {}
    seen = set()
    for row in read_jsonl(release / _REFERENCE):
        doc_id = row.get("doc_id")
        if doc_id not in notices:
            continue
        if doc_id in seen:
            raise ValueError(f"Duplicate held-out annotation for {doc_id}")
        seen.add(doc_id)
        annotation = Annotation.model_validate(row)
        events.update(
            {
                (doc_id, event_id): context
                for event_id, (context, _) in _event_texts(notices[doc_id], annotation).items()
            }
        )
    if seen != notices.keys():
        raise ValueError("Curated annotations do not cover the held-out notices")

    sources = {doc_id: notice.source_type for doc_id, notice in notices.items()}
    profiles = _load_profiles(heldout, record)
    pairs = _load_sample(sample, events, profiles, assignments, sources, 50)
    for split, pair_count in (("test", 23400), ("domain_test", 14450)):
        subset = [pair for pair in pairs if expected[pair.doc_id] == split]
        labels = Counter(f"{sources[pair.doc_id]}/{pair.label}" for pair in subset)
        if (
            len(subset) != pair_count
            or (_inventory(subset) | {"labels_by_source": labels}) != record["splits"][split]
        ):
            raise ValueError(f"Held-out {split} inventory disagrees with the sample record")
    hashes.update(
        {
            "sample.jsonl": _SAMPLE_SHA256,
            "sample.record.json": file_sha256(manifest),
            "profiles.jsonl": file_sha256(heldout / "profiles.jsonl"),
        }
    )
    return pairs, expected, hashes
