import json
from collections import Counter
from importlib import import_module
from pathlib import Path
from typing import cast

import numpy as np
import pytest
from smartnotice.cli import main
from smartnotice.io import file_sha256, read_jsonl
from smartnotice.modeling.applicability_metrics import LABELS
from smartnotice.modeling.bamibert_data import BamiDataset, BamiPair
from smartnotice.schemas import Applicability

pytest.importorskip("torch")
pytest.importorskip("transformers")
training = import_module("smartnotice.modeling.bamibert_training")


def _pairs(split: str, group_count: int) -> list[BamiPair]:
    return [
        BamiPair(
            doc_id=f"{split}-doc-{group}",
            event_id="e1",
            profile_id=f"p{label_index}-{profile}",
            group_id=f"{split}-group-{group}",
            label=cast(Applicability, label),
            context=f"{split}/{group}/{label_index}",
            profile_text=f"synthetic profile {profile}",
        )
        for group in range(group_count)
        for label_index, label in enumerate(LABELS)
        for profile in range(4)
    ]


class _FakeEngine:
    def __init__(self) -> None:
        self.fits: list[set[int]] = []
        self.holdouts: list[set[int]] = []

    def encode(self, contexts: list[str], profiles: list[str]) -> list[str]:
        assert len(contexts) == len(profiles)
        return contexts

    def fit(self, encoded, labels, indices, *, encoder_layers, learning_rate, epochs, seed):
        assert all(encoded[index].startswith("train/") for index in indices)
        assert all(int(encoded[index].rsplit("/", 1)[1]) == labels[index] for index in indices)
        self.fits.append({int(encoded[index].split("/")[1]) for index in indices})
        return encoder_layers, {"seed": seed}

    def predict(self, model, encoded, indices) -> np.ndarray:
        if encoded[0].startswith("train/"):
            self.holdouts.append({int(encoded[index].split("/")[1]) for index in indices})
        probabilities = np.empty((len(indices), len(LABELS)))
        for row, index in enumerate(indices):
            choice = int(encoded[index].rsplit("/", 1)[1]) if model else LABELS.index("UNCLEAR")
            confidence = 0.55 if choice == LABELS.index("APPLIES") else 0.80
            probabilities[row] = (1 - confidence) / (len(LABELS) - 1)
            probabilities[row, choice] = confidence
        return probabilities

    def save(self, model, destination: Path) -> None:
        destination.mkdir()
        (destination / "model.safetensors").write_bytes(b"synthetic checkpoint")


def test_bamibert_pair_cap_is_deterministic_and_preserves_order() -> None:
    ordered = _pairs("train", 3)
    sampled = training.sample_bamibert_training_pairs(ordered, cap=2, seed=7)

    assert sampled == training.sample_bamibert_training_pairs(ordered, cap=2, seed=7)
    assert sampled == [row for row in ordered if row in sampled]
    counts = Counter((row.doc_id, row.event_id, row.label) for row in sampled)
    assert len(counts) == 3 * len(LABELS)
    assert set(counts.values()) == {2}
    with pytest.raises(ValueError, match="cap must be positive"):
        training.sample_bamibert_training_pairs(ordered, cap=0)


def test_bamibert_tuning_keeps_validation_fixed_and_supports_decision_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    partitions = {"train": _pairs("train", 3), "validation": _pairs("validation", 2)}
    inventory = {
        split: {
            "documents": len({row.doc_id for row in rows}),
            "groups": len({row.group_id for row in rows}),
            "events": len({(row.doc_id, row.event_id) for row in rows}),
            "pairs": len(rows),
            "labels": dict(Counter(row.label for row in rows)),
        }
        for split, rows in partitions.items()
    }
    dataset = BamiDataset(
        partitions=partitions,
        inventory=inventory,
        record={
            "dataset_release": "synthetic-bamibert",
            "profile_set_sha256": "a" * 64,
            "label_origin": "constraint_rule",
        },
        input_hashes={},
    )
    checkpoint = tmp_path / "base"
    checkpoint.mkdir()
    for name in training._BASE_FILES:
        (checkpoint / name).write_bytes(b"synthetic base file")
    engine = _FakeEngine()
    monkeypatch.setattr(training, "BamiEngine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(training, "load_bamibert_data", lambda *args: dataset)

    run = tmp_path / "tuned"
    main(
        [
            "train-applicability-bamibert",
            "--split-dir",
            str(tmp_path / "release"),
            "--snapshot",
            str(tmp_path / "frozen"),
            "--checkpoint",
            str(checkpoint),
            "--output",
            str(run),
            "--seeds",
            "42",
            "--tune",
        ]
    )
    train_groups = {0, 1, 2}
    assert engine.fits[-1] == train_groups
    assert len(engine.holdouts) == 6
    for fit, held in zip(engine.fits[:-1], engine.holdouts, strict=True):
        assert len(held) == 1
        assert fit == train_groups - held
    assert all(engine.holdouts.count({group}) == 2 for group in train_groups)
    assert len(read_jsonl(run / "train_rows.jsonl")) == 18

    selection = json.loads((run / "selection.json").read_bytes())
    assert selection["selection_split"] == "train"
    assert selection["selected"] == "last_block"
    assert selection["candidates"]["last_block"]["oof_macro_f1"] == 1.0
    assert selection["candidates"]["head_only"]["oof_macro_f1"] < 1.0
    folds = read_jsonl(run / "folds.jsonl")
    assert {row["group_id"] for row in folds} == {row.group_id for row in partitions["train"]}
    assert {row["fold"] for row in folds} == train_groups

    predictions = read_jsonl(run / "predictions.jsonl")
    for row, prediction in zip(partitions["validation"], predictions, strict=True):
        assert {key: prediction[key] for key in row.metadata()} == row.metadata()
        assert (prediction["model"], prediction["seed"]) == ("bamibert", 42)
    metrics = json.loads((run / "metrics.json").read_bytes())
    assert metrics["models"]["bamibert"]["by_seed"]["42"]["macro_f1"] == 1.0
    record = json.loads((run / "record.json").read_bytes())
    for name in ("selection.json", "predictions.jsonl", "checkpoint/model.safetensors"):
        assert record["output_sha256"][name] == file_sha256(run / name)

    decision = tmp_path / "decision"
    main(
        [
            "apply-applicability-decision",
            "--run",
            str(run),
            "--output",
            str(decision),
            "--model",
            "bamibert",
            "--threshold",
            "0.60",
        ]
    )
    decisions = read_jsonl(decision / "predictions.jsonl")
    for prediction, revised in zip(predictions, decisions, strict=True):
        changed = prediction["label"] == "APPLIES"
        assert revised["original_predicted_label"] == prediction["predicted_label"]
        assert revised["probabilities"] == prediction["probabilities"]
        assert revised["changed_to_unclear"] == changed
        assert revised["predicted_label"] == ("UNCLEAR" if changed else prediction["label"])
    decision_metrics = json.loads((decision / "metrics.json").read_bytes())
    assert decision_metrics["bamibert_fixed_threshold"]["by_seed"]["42"]["applies_recall"] == 0.0
    assert file_sha256(run / "predictions.jsonl") == record["output_sha256"]["predictions.jsonl"]
