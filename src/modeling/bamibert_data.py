"""Join frozen applicability labels to the text available to a cross-encoder.

The event and profile templates follow the applicability trainer at fc71355.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import cast, get_args

from smartnotice.io import read_jsonl, verify_file_hashes
from smartnotice.labeling.applicability_snapshot import _load_assignments, _load_partition
from smartnotice.labeling.llm import json_sha256
from smartnotice.labeling.validation import validate_annotation
from smartnotice.schemas import Annotation, Applicability, Notice, Profile

_SPLITS = ("train", "validation")
_LABELS = get_args(Applicability)
_PROFILE_FIELDS = {
    "cohort": "Khóa tuyển sinh",
    "degree_level": "Bậc học",
    "major": "Ngành",
    "program": "Chương trình",
    "status": "Trạng thái",
}


@dataclass(frozen=True)
class BamiPair:
    """Keep scoring identifiers and label alongside the two model inputs."""

    doc_id: str
    event_id: str
    profile_id: str
    group_id: str
    label: Applicability
    context: str = field(repr=False)
    profile_text: str = field(repr=False)

    def metadata(self) -> dict[str, str]:
        """Return identifiers and the reference label for prediction records."""
        return {
            "doc_id": self.doc_id,
            "event_id": self.event_id,
            "profile_id": self.profile_id,
            "group_id": self.group_id,
            "label": self.label,
        }


@dataclass(frozen=True)
class BamiDataset:
    """Hold verified train and validation pairs and their input provenance."""

    partitions: dict[str, list[BamiPair]] = field(repr=False)
    inventory: dict
    record: dict
    input_hashes: dict[str, dict[str, str]]


def _event_texts(notice: Notice, annotation: Annotation) -> dict[str, tuple[str, str]]:
    validate_annotation(annotation, notice)
    spans = {span.span_id: span for span in annotation.spans}
    sentences = {sentence.sentence_id: sentence for sentence in notice.sentences}
    result = {}
    for event in annotation.events:
        linked = [spans[argument.span_id] for argument in event.arguments]
        evidence = [sentences[identifier] for identifier in event.evidence_sentence_ids]
        context = "\n".join(
            [
                f"Công việc: {spans[event.action_span_id].text}",
                *(f"Đối tượng: {span.text}" for span in linked if span.label == "AUDIENCE"),
                *(f"Điều kiện: {span.text}" for span in linked if span.label == "CONDITION"),
                *(sentence.text for sentence in sorted(evidence, key=lambda item: item.start)),
            ]
        )
        result[event.event_id] = context, "\n".join(sentence.text for sentence in evidence)
    return result


def _profile_text(values: dict) -> str:
    return " | ".join(
        f"{title}: {values[name] if values[name] is not None else 'chưa cung cấp'}"
        for name, title in _PROFILE_FIELDS.items()
    )


def _load_pairs(
    path: Path,
    notices: list[Notice],
    annotations: list[Annotation],
    assignments: dict[str, dict[str, str]],
    profiles: dict[str, dict],
    profile_hash: str,
) -> list[BamiPair]:
    documents = {notice.doc_id: notice for notice in notices}
    events = {}
    annotation_hashes = {}
    for annotation in annotations:
        doc_id = annotation.doc_id
        events.update(
            {
                (doc_id, event_id): material
                for event_id, material in _event_texts(documents[doc_id], annotation).items()
            }
        )
        annotation_hashes[doc_id] = json_sha256(annotation.model_dump(mode="json"))
    profile_texts = {identifier: _profile_text(values) for identifier, values in profiles.items()}

    pairs = []
    seen = set()
    for number, row in enumerate(read_jsonl(path), 1):
        location = f"{path.name} line {number}"
        fields = ("doc_id", "event_id", "profile_id")
        if not isinstance(row, dict) or any(
            not isinstance(row.get(field), str) or not row[field] for field in fields
        ):
            raise ValueError(f"{location} has invalid pair identifiers")
        doc_id, event_id, profile_id = (row[field] for field in fields)
        key = (doc_id, event_id, profile_id)
        event = events.get((doc_id, event_id))
        if key in seen or event is None or profile_id not in profiles:
            raise ValueError(f"{location} has a duplicate or unknown event/profile pair")
        context, evidence = event
        if (
            row.get("profile_set_sha256") != profile_hash
            or row.get("annotation_sha256") != annotation_hashes[doc_id]
            or row.get("profile") != profiles[profile_id]
            or row.get("event_text") != evidence
            or row.get("label_origin") != "constraint_rule"
            or row.get("label") not in _LABELS
        ):
            raise ValueError(f"{location} disagrees with verified evidence, profiles, or labels")
        pairs.append(
            BamiPair(
                doc_id=doc_id,
                event_id=event_id,
                profile_id=profile_id,
                group_id=assignments[doc_id]["group_id"],
                label=cast(Applicability, row["label"]),
                context=context,
                profile_text=profile_texts[profile_id],
            )
        )
        seen.add(key)
    if not pairs or len(seen) != len(events) * len(profiles):
        raise ValueError(f"{path.parent.name} must contain the complete frozen event/profile panel")
    return pairs


def _inventory(pairs: list[BamiPair]) -> dict:
    counts = Counter(pair.label for pair in pairs)
    return {
        "documents": len({pair.doc_id for pair in pairs}),
        "groups": len({pair.group_id for pair in pairs}),
        "events": len({(pair.doc_id, pair.event_id) for pair in pairs}),
        "pairs": len(pairs),
        "labels": {label: counts[label] for label in _LABELS},
    }


def load_bamibert_data(split_dir: Path, snapshot_dir: Path) -> BamiDataset:
    """Load train and validation cross-encoder inputs in frozen pair order.

    Verify the release, pair snapshot, complete profile panels, labels, and
    source evidence before joining them. Raise ValueError for mismatched
    checksums, annotations, group boundaries or pair counts.
    """
    record_bytes = (snapshot_dir / "record.json").read_bytes()
    record = json.loads(record_bytes)
    if not isinstance(record, dict) or record.get("label_origin") != "constraint_rule":
        raise ValueError("Expected a frozen applicability snapshot with constraint-rule labels")
    release_hashes = verify_file_hashes(
        split_dir,
        record.get("source_sha256"),
        (
            "assignments.jsonl",
            "checksums.json",
            "record.json",
            *(f"{split}/{name}.jsonl" for split in _SPLITS for name in ("notices", "annotations")),
        ),
        "Release",
    )
    snapshot_hashes = verify_file_hashes(
        snapshot_dir,
        record.get("output_sha256"),
        ("assignments.jsonl", "profiles.jsonl", *(f"{split}/pairs.jsonl" for split in _SPLITS)),
        "Snapshot",
    )
    if snapshot_hashes["assignments.jsonl"] != release_hashes["assignments.jsonl"]:
        raise ValueError("Snapshot assignments differ from the frozen release")
    assignments = _load_assignments(split_dir / "assignments.jsonl")
    panel = [Profile.model_validate(row) for row in read_jsonl(snapshot_dir / "profiles.jsonl")]
    profiles = {profile.profile_id: profile.model_dump(exclude={"profile_id"}) for profile in panel}
    profile_hash = json_sha256([profile.model_dump(mode="json") for profile in panel])
    if (
        not panel
        or len(panel) != len(profiles)
        or len(panel) != record.get("profile_count")
        or profile_hash != record.get("profile_set_sha256")
    ):
        raise ValueError("Frozen profile panel disagrees with the snapshot record")
    partitions = {}
    inventories = {}
    for split in _SPLITS:
        notices, annotations = _load_partition(split_dir / split, split, assignments)
        pairs = _load_pairs(
            snapshot_dir / split / "pairs.jsonl",
            notices,
            annotations,
            assignments,
            profiles,
            profile_hash,
        )
        inventory = _inventory(pairs)
        if any(
            inventory[name] != record.get("splits", {}).get(split, {}).get(name)
            for name in ("events", "pairs", "labels")
        ):
            raise ValueError(
                f"{split} event, pair, or label counts disagree with the snapshot record"
            )
        partitions[split] = pairs
        inventories[split] = inventory
    return BamiDataset(
        partitions=partitions,
        inventory=inventories,
        record=record,
        input_hashes={
            "release": release_hashes,
            "snapshot": {"record.json": sha256(record_bytes).hexdigest(), **snapshot_hashes},
        },
    )
