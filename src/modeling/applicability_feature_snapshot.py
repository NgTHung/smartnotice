"""Export aligned structured feature matrices for frozen applicability pairs."""

import json
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from platform import python_version
from tempfile import TemporaryDirectory
from typing import get_args

import numpy as np
from scipy.sparse import save_npz
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.modeling.applicability_features import FeatureBuilder, build_inputs
from smartnotice.modeling.lexicon import DEFAULT_LEXICON_PATH, load_lexicon
from smartnotice.schemas import Annotation, Applicability, Notice

_SPLITS = ("train", "validation")
_PARTITION_FILES = tuple(
    f"{split}/{name}.jsonl" for split in _SPLITS for name in ("notices", "annotations")
)
_PAIR_FILES = tuple(f"{split}/pairs.jsonl" for split in _SPLITS)
_ROW_KEYS = ("doc_id", "event_id", "profile_id")
_LABELS = get_args(Applicability)


def _file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _verify_hashes(
    root: Path, expected: object, names: tuple[str, ...], description: str
) -> dict[str, str]:
    if not isinstance(expected, dict):
        raise ValueError(f"Missing {description} checksums in snapshot record")
    hashes = {}
    for name in names:
        digest = _file_sha256(root / name)
        if digest != expected.get(name):
            raise ValueError(f"{description} checksum mismatch for {name}")
        hashes[name] = digest
    return hashes


def _row_metadata(
    pairs: list[dict], assignments: dict[str, dict], split: str, profile_set_sha256: str
) -> list[dict]:
    rows = []
    keys = set()
    for number, pair in enumerate(pairs, 1):
        key = tuple(pair[field] for field in _ROW_KEYS)
        assignment = assignments.get(pair["doc_id"])
        if assignment is None or assignment["split"] != split:
            raise ValueError(f"{split} pair line {number} violates frozen assignments")
        if key in keys:
            raise ValueError(f"{split} pair line {number} repeats a pair ID")
        if (
            pair.get("profile_set_sha256") != profile_set_sha256
            or pair.get("label_origin") != "constraint_rule"
            or pair.get("label") not in _LABELS
        ):
            raise ValueError(f"{split} pair line {number} has invalid label or profile provenance")
        rows.append(
            {field: pair[field] for field in _ROW_KEYS}
            | {"group_id": assignment["group_id"], "label": pair["label"]}
        )
        keys.add(key)
    return rows


def build_applicability_features(
    split_dir: Path,
    snapshot_dir: Path,
    output_dir: Path,
    *,
    lexicon_path: Path = DEFAULT_LEXICON_PATH,
) -> dict:
    """Export structured comparison features with one row per frozen pair.

    Use annotated audience and condition spans from the original train and
    validation partitions. Fit the common column layout on train. Write CSR
    matrices, separate row metadata, and a checksum record to a new directory.

    Raise ValueError on a checksum or alignment error and FileExistsError
    when the output already exists. Return the saved artifact record.
    """
    split_dir, snapshot_dir = split_dir.resolve(), snapshot_dir.resolve()
    output_dir = output_dir.absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"Feature output already exists: {output_dir}")
    if any(output_dir.resolve().is_relative_to(path) for path in (split_dir, snapshot_dir)):
        raise ValueError("Feature output must be outside the input directories")

    snapshot_record = (snapshot_dir / "record.json").read_bytes()
    snapshot = json.loads(snapshot_record)
    if not isinstance(snapshot, dict) or snapshot.get("label_origin") != "constraint_rule":
        raise ValueError("Expected an applicability snapshot with constraint-rule labels")
    profile_set_sha256 = snapshot["profile_set_sha256"]
    release_hashes = _verify_hashes(
        split_dir,
        snapshot.get("source_sha256"),
        ("assignments.jsonl", *_PARTITION_FILES),
        "Release",
    )
    snapshot_hashes = _verify_hashes(
        snapshot_dir,
        snapshot.get("output_sha256"),
        ("assignments.jsonl", "profiles.jsonl", *_PAIR_FILES),
        "Snapshot",
    )
    if snapshot_hashes["assignments.jsonl"] != release_hashes["assignments.jsonl"]:
        raise ValueError("Snapshot assignments differ from the frozen release")
    assignments = {row["doc_id"]: row for row in read_jsonl(snapshot_dir / "assignments.jsonl")}
    lexicon, lexicon_sha256 = load_lexicon(lexicon_path)
    builder = FeatureBuilder(lexicon, tfidf=False, source_feature=True)
    record = {
        "dataset_release": snapshot["dataset_release"],
        "profile_set_sha256": profile_set_sha256,
        "label_origin": snapshot["label_origin"],
        "audience_source": "human",
        "tfidf": False,
        "source_feature": True,
        "lexicon_version": lexicon.version,
        "lexicon_sha256": lexicon_sha256,
        "source_review": snapshot.get("source_review", {}),
        "python_version": python_version(),
        "library_versions": {name: version(name) for name in ("numpy", "scipy", "scikit-learn")},
        "source_sha256": {
            "release": release_hashes,
            "snapshot": {"record.json": sha256(snapshot_record).hexdigest(), **snapshot_hashes},
        },
        "output_sha256": {},
        "splits": {},
    }
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".applicability-features-", dir=output_dir.parent) as temporary:
        staging = Path(temporary)
        for split in _SPLITS:
            pairs = read_jsonl(snapshot_dir / split / "pairs.jsonl")
            if not pairs or len(pairs) != snapshot["splits"][split]["pairs"]:
                raise ValueError(f"{split} pair count differs from the snapshot record")
            notices = [
                Notice.model_validate(row)
                for row in read_jsonl(split_dir / split / "notices.jsonl")
            ]
            annotations = [
                Annotation.model_validate(row)
                for row in read_jsonl(split_dir / split / "annotations.jsonl")
            ]
            items = build_inputs(pairs, notices, annotations, "human")
            rows = _row_metadata(pairs, assignments, split, profile_set_sha256)
            if split == "train":
                builder.fit(items)
            matrix = builder.transform(items)
            if matrix.shape != (len(rows), len(builder.feature_names)):
                raise ValueError(f"{split} feature matrix does not match its rows and columns")
            if not np.isfinite(matrix.data).all():
                raise ValueError(f"{split} feature matrix contains a nonfinite value")
            write_jsonl(staging / split / "rows.jsonl", rows)
            save_npz(staging / split / "features.npz", matrix)
            record["splits"][split] = {"rows": matrix.shape[0], "features": matrix.shape[1]}
            for filename in ("rows.jsonl", "features.npz"):
                name = f"{split}/{filename}"
                record["output_sha256"][name] = _file_sha256(staging / name)

        names_path = staging / "feature_names.json"
        names_path.write_text(
            json.dumps(builder.feature_names, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        record["output_sha256"][names_path.name] = _file_sha256(names_path)
        (staging / "record.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError(f"Feature output already exists: {output_dir}")
        staging.rename(output_dir)
    return record
