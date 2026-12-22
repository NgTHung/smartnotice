"""Verify grouped candidate filtering and offset provenance on synthetic data."""

import hashlib
import json
import pickle
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from smartnotice.io import read_jsonl, text_sha256, write_jsonl
from smartnotice.labeling.candidate_data import CandidateCorpus
from smartnotice.labeling.candidate_generation import LABELS, generate_span_candidates
from smartnotice.labeling.candidate_metrics import evaluate_candidates
from smartnotice.labeling.llm import json_sha256
from smartnotice.preprocessing.split import group_documents
from smartnotice.preprocessing.text import segment_sentences
from smartnotice.schemas import Notice


def test_candidate_generator_preserves_overlap_and_repeated_offsets(notices):
    text = (
        "Đối tượng: sinh viên K24. Không cần nộp hồ sơ trước ngày 25/11/2026. "
        "Qua https://example.invalid/form. Qua https://example.invalid/form."
    )
    notice = notices[0].model_copy(
        update={"text": text, "sentences": segment_sentences(text), "attachments": []}
    )
    candidates = generate_span_candidates(notice, dict.fromkeys(LABELS, 12))
    assert all(text[row.start : row.end] == row.text for row in candidates)
    pairs = {(row.text, row.proposed_label) for row in candidates}
    assert {
        ("sinh viên K24", "AUDIENCE"),
        ("nộp hồ sơ", "ACTION"),
        ("Không cần nộp hồ sơ", "ACTION"),
        ("25/11/2026", "TIME"),
    } <= pairs
    audience = next(row for row in candidates if row.text == "sinh viên K24")
    assert set(audience.rule_ids) >= {"field.value", "anchor.audience"}
    urls = [row for row in candidates if "channel.url" in row.rule_ids]
    assert len(urls) == 2 and urls[0].start < urls[1].start


def test_metrics_keep_generator_misses_in_full_recall_denominator():
    metrics = evaluate_candidates(
        [
            {
                "source": "email",
                "gold": {(0, 3, "ACTION"), (6, 9, "ACTION"), (12, 15, "TIME")},
                "emitted": {(0, 3, "ACTION"), (6, 9, "ACTION"), (12, 16, "TIME")},
                "kept": {(0, 3, "ACTION"), (12, 16, "TIME")},
            },
            {"source": "web", "gold": {(0, 5, "TIME")}, "emitted": set(), "kept": set()},
        ]
    )["overall"]
    assert metrics["candidate_recall"] == 0.5
    assert metrics["overlap_coverage"] == 0.75
    assert metrics["binary_positive"]["recall"] == 0.5
    assert metrics["exact_typed_span"]["recall"] == 0.25
    assert metrics["generated_gold_rejection_rate"] == 0.5


def test_generator_offers_a_boundary_at_the_learned_phrase_limit(notices):
    text = "Đăng ký dự thi vòng tuyển chọn của trường vào tháng sau."
    notice = notices[0].model_copy(
        update={"text": text, "sentences": segment_sentences(text), "attachments": []}
    )
    limits = dict.fromkeys(LABELS, 7)
    action = {
        row.text
        for row in generate_span_candidates(notice, limits)
        if row.proposed_label == "ACTION"
    }
    assert "Đăng ký dự thi vòng tuyển chọn" in action
    assert all(len(phrase.split()) <= 7 for phrase in action)


def test_frozen_groups_cannot_cross_splits(tmp_path):
    assignments = [
        {"doc_id": "a", "group_id": "same", "split": "train", "text_sha256": "0" * 64},
        {"doc_id": "b", "group_id": "same", "split": "test", "text_sha256": "1" * 64},
    ]
    write_jsonl(tmp_path / "assignments.jsonl", assignments)
    reviews = tmp_path / "reviews.jsonl"
    write_jsonl(reviews, [])
    with pytest.raises(ValueError, match="crosses frozen splits"):
        CandidateCorpus(tmp_path, reviews, synthetic=True)


@pytest.mark.parametrize(
    ("first", "second", "same_group", "reject"),
    [
        ("train", "test", False, True),
        ("train", "train", False, True),
        ("train", "train", True, False),
        ("domain_test", "excluded", True, False),
    ],
)
def test_frozen_text_hashes_cannot_cross_groups(tmp_path, first, second, same_group, reject):
    write_jsonl(
        tmp_path / "assignments.jsonl",
        [
            {
                "doc_id": doc,
                "group_id": "shared" if same_group else doc,
                "split": split,
                "text_sha256": "0" * 64,
            }
            for doc, split in (("a", first), ("b", second))
        ],
    )
    if reject:
        with pytest.raises(ValueError, match="Identical prepared text belongs to different groups"):
            CandidateCorpus(tmp_path)
    else:
        assert len(CandidateCorpus(tmp_path).assignments) == 2


@pytest.mark.parametrize("missing", ["split", "group_id", "text_sha256"])
def test_incomplete_frozen_assignment_names_the_document(tmp_path, missing):
    row = {"doc_id": "example", "group_id": "group", "split": "train", "text_sha256": "0" * 64}
    del row[missing]
    write_jsonl(tmp_path / "assignments.jsonl", [row])
    reviews = tmp_path / "reviews.jsonl"
    write_jsonl(reviews, [])
    with pytest.raises(ValueError, match=rf"example.*{missing}"):
        CandidateCorpus(tmp_path, reviews, synthetic=True)


def test_existing_output_and_invalid_pickle_have_safe_cli_errors(tmp_path, capsys):
    pytest.importorskip("sklearn")
    from smartnotice.labeling.candidate_cli import main

    artifact = tmp_path / "malformed.pkl"
    artifact.write_bytes(pickle.dumps({"artifact_version": 1}))
    notices = tmp_path / "missing-notices.jsonl"
    output = tmp_path / "inference.jsonl"
    report = tmp_path / "inference.jsonl.report.json"
    report.write_text("keep", encoding="utf-8")
    args = [
        "predict",
        "--models",
        str(artifact),
        "--notices",
        str(notices),
        "--output",
        str(output),
    ]
    with pytest.raises(SystemExit, match="^1$"):
        main(args)
    assert "already exists" in capsys.readouterr().err
    assert report.read_text(encoding="utf-8") == "keep"
    report.unlink()
    with pytest.raises(SystemExit, match="^1$"):
        main(args)
    assert "Invalid model checkpoint" in capsys.readouterr().err
    assert not output.exists()


@pytest.fixture
def candidate_snapshot(tmp_path):
    fixture = tmp_path / "fixture"
    script = Path(__file__).resolve().parents[1] / "tools/create_candidate_demo.py"
    subprocess.run([sys.executable, str(script), str(fixture)], check=True)
    return fixture


def test_demo_families_stay_in_one_split(candidate_snapshot):
    rows = read_jsonl(candidate_snapshot / "assignments.jsonl")
    split_by_id = {row["doc_id"]: row["split"] for row in rows}
    notices = [
        Notice.model_validate(row)
        for path in sorted(candidate_snapshot.glob("*/notices.jsonl"))
        for row in read_jsonl(path)
    ]
    for ordered in (notices, list(reversed(notices))):
        groups = group_documents(ordered, similarity=0.8)
        assert len(set(groups.values())) == len(
            {(group, split_by_id[doc]) for doc, group in groups.items()}
        )


def test_source_group_cannot_cross_training_folds(candidate_snapshot):
    path = candidate_snapshot / "train" / "notices.jsonl"
    notices = read_jsonl(path)
    notices[1]["group_id"] = notices[0]["group_id"]
    write_jsonl(path, notices)
    corpus = CandidateCorpus(candidate_snapshot, synthetic=True)
    with pytest.raises(ValueError, match="source group belongs to different frozen groups"):
        corpus.load_snapshot("train")


@pytest.mark.parametrize("tune_on_validation", [False, True])
def test_train_evaluate_and_predict_combined_models(
    tmp_path, candidate_snapshot, tune_on_validation
):
    pytest.importorskip("sklearn")
    from smartnotice.labeling.candidate_cli import main

    fixture = candidate_snapshot
    shared = ["--snapshot", str(fixture), "--reviews", str(fixture / "span-reviews.jsonl")]
    train_dir = tmp_path / "train"
    threshold_args = ["--tune-thresholds-on-validation"] if tune_on_validation else []
    main(["train", "--synthetic", *threshold_args, *shared, "--output", str(train_dir)])
    report = json.loads((train_dir / "report.json").read_text(encoding="utf-8"))
    assert report["group_cv"]["status"] == "completed"
    assert set(report["split_counts"]) == {"train", "validation"}
    source = "validation" if tune_on_validation else "train_group_cv"
    assert report["threshold_source"] == source
    validation_predictions = read_jsonl(train_dir / "predictions.jsonl")
    for name, selection in report["group_cv"]["selected"].items():
        if tune_on_validation:
            rows = [row for row in validation_predictions if row["system"] == name]
            score = report["validation"][name]["selected_threshold"]["overall"]
            gold = score["gold"]
            kept = [
                [r for r in rows if r["score"] >= threshold]
                for threshold in {r["score"] for r in rows}
            ]
            expected_f1 = max(
                2 * sum(row["target"] for row in group) / (gold + len(group)) for group in kept
            )
            assert score["exact_typed_span"]["f1"] == expected_f1
        else:
            assert report["models"][name]["threshold"] == selection["threshold"]
        assert sum(fold["documents"] for fold in selection["folds"]) == 3
    models = ["--models", str(train_dir / "models.pkl")]
    domain = tmp_path / "domain"
    main(["evaluate", *models, *shared, "--split", "domain_test", "--output", str(domain)])
    output = tmp_path / "inference.jsonl"
    main(
        [
            "predict",
            *models,
            "--notices",
            str(fixture / "domain_test" / "notices.jsonl"),
            "--output",
            str(output),
        ]
    )
    names = {"logistic_combined", "forest_combined", "lightgbm_combined"}
    predictions = read_jsonl(output)
    provenance = json.loads(
        output.with_name(output.name + ".report.json").read_text(encoding="utf-8")
    )
    assert provenance["prediction_rows"] == len(predictions)
    assert provenance["synthetic"] is True
    assert provenance["threshold_source"] == source
    assert (
        provenance["checkpoint_sha256"]
        == hashlib.sha256((train_dir / "models.pkl").read_bytes()).hexdigest()
    )
    notice_file = fixture / "domain_test" / "notices.jsonl"
    assert (
        provenance["input_hashes"]["notices"]
        == hashlib.sha256(notice_file.read_bytes()).hexdigest()
    )
    assert {row["system"] for row in predictions} == names
    assert all("target" not in row and "text" not in row for row in predictions)
    keys = ("system", "start", "end", "proposed_label", "score", "prediction")
    expected = read_jsonl(domain / "predictions.jsonl")
    assert {tuple(row[key] for key in keys) for row in predictions} == {
        tuple(row[key] for key in keys) for row in expected if row["system"] in names
    }
    real_notices = tmp_path / "real-notices.jsonl"
    write_jsonl(real_notices, [{**row, "synthetic": False} for row in read_jsonl(notice_file)])
    rejected = tmp_path / "rejected.jsonl"
    with pytest.raises(SystemExit, match="^1$"):
        main(["predict", *models, "--notices", str(real_notices), "--output", str(rejected)])
    assert not rejected.exists()
    assert not rejected.with_name(rejected.name + ".report.json").exists()
    partial = pickle.loads((train_dir / "models.pkl").read_bytes())
    del partial["models"]["lightgbm_combined"]
    partial_models = tmp_path / "partial.pkl"
    partial_models.write_bytes(pickle.dumps(partial))
    partial_output = tmp_path / "partial.jsonl"
    with pytest.raises(SystemExit, match="^1$"):
        main(
            [
                "predict",
                "--models",
                str(partial_models),
                "--notices",
                str(notice_file),
                "--output",
                str(partial_output),
            ]
        )
    assert not partial_output.exists()


def test_development_folds_tune_on_train_and_validation_only(tmp_path, candidate_snapshot):
    pytest.importorskip("sklearn")
    from smartnotice.labeling.candidate_cli import main

    fixture = candidate_snapshot
    shared = ["--snapshot", str(fixture), "--reviews", str(fixture / "span-reviews.jsonl")]
    with pytest.raises(SystemExit, match="^2$"):
        main(
            [
                "train",
                "--synthetic",
                "--tune-thresholds-on-validation",
                "--development-folds",
                "2",
                *shared,
                "--output",
                str(tmp_path / "rejected"),
            ]
        )
    train_dir = tmp_path / "train"
    main(["train", "--synthetic", "--development-folds", "2", *shared, "--output", str(train_dir)])
    report = json.loads((train_dir / "report.json").read_text(encoding="utf-8"))
    assert report["threshold_source"] == "development_group_cv"
    assert "validation" not in report
    development = {
        row["doc_id"]
        for split in ("train", "validation")
        for row in read_jsonl(fixture / split / "notices.jsonl")
    }
    test_ids = {row["doc_id"] for row in read_jsonl(fixture / "test" / "notices.jsonl")}
    for name, selection in report["group_cv"]["selected"].items():
        assert report["models"][name]["threshold"] == selection["threshold"]
        assert sum(fold["documents"] for fold in selection["folds"]) == len(development)
        scored = report["development_out_of_fold"][name]["selected_threshold"]["overall"]
        assert scored["documents"] == len(development)
    predictions = read_jsonl(train_dir / "predictions.jsonl")
    assert {row["system"] for row in predictions} >= {"lightgbm_combined", "forest_combined"}
    assert {row["doc_id"] for row in predictions} <= development
    assert not {row["doc_id"] for row in predictions} & test_ids
    domain = tmp_path / "domain"
    models = ["--models", str(train_dir / "models.pkl")]
    main(["evaluate", *models, *shared, "--split", "test", "--output", str(domain)])
    evaluated = json.loads((domain / "report.json").read_text(encoding="utf-8"))
    assert evaluated["threshold_source"] == "development_group_cv"
    assert "lightgbm_combined" in evaluated["metrics"]


def test_validation_annotation_does_not_select_model_or_threshold(candidate_snapshot):
    pytest.importorskip("sklearn")
    from smartnotice.labeling.candidate_experiment import train_candidate_filters

    corpus = CandidateCorpus(
        candidate_snapshot, candidate_snapshot / "span-reviews.jsonl", synthetic=True
    )
    train, validation = (corpus.load(split) for split in ("train", "validation"))
    _, baseline, _ = train_candidate_filters(train, validation, seed=42)
    # Keep the same prepared notice but replace its annotation with an empty review.
    item = validation[0]
    annotation = {**item.annotation, "spans": []}
    review = item.review.model_copy(update={"annotation_sha256": json_sha256(annotation)})
    without_spans = replace(item, spans=[], annotation=annotation, review=review)
    _, changed, _ = train_candidate_filters(train, [without_spans], seed=42)
    assert changed["models"] == baseline["models"]
    assert changed["group_cv"] == baseline["group_cv"]
    assert changed["validation"]["rules"]["selected_threshold"]["overall"]["gold"] == 0
    with pytest.raises(ValueError, match="Validation threshold tuning requires a positive"):
        train_candidate_filters(train, [without_spans], seed=42, tune_thresholds_on_validation=True)


def test_small_training_set_uses_fixed_threshold_and_scores_empty_validation(candidate_snapshot):
    pytest.importorskip("sklearn")
    from smartnotice.labeling.candidate_experiment import train_candidate_filters

    corpus = CandidateCorpus(
        candidate_snapshot, candidate_snapshot / "span-reviews.jsonl", synthetic=True
    )
    train, validation = (corpus.load(split) for split in ("train", "validation"))
    item = validation[0]
    notice = item.notice.model_copy(update={"text": "Thông báo.", "sentences": []})
    annotation = {**item.annotation, "spans": []}
    review = item.review.model_copy(
        update={"text_sha256": text_sha256(notice), "annotation_sha256": json_sha256(annotation)}
    )
    empty = replace(item, notice=notice, spans=[], annotation=annotation, review=review)
    _, report, predictions = train_candidate_filters(train[:1], [empty], seed=42)
    assert report["group_cv"]["status"] == "insufficient_groups"
    assert report["threshold_source"] == "fixed_default"
    assert {spec["threshold"] for spec in report["models"].values()} == {0.5}
    assert report["validation"]["rules"]["selected_threshold"]["overall"]["documents"] == 1
    assert predictions == []
