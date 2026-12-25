import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("sklearn")
lightgbm = pytest.importorskip("lightgbm")

from applicability_fixture import make_corpus  # noqa: E402
from smartnotice.io import write_jsonl  # noqa: E402
from smartnotice.modeling.applicability_features import FeatureBuilder, build_inputs  # noqa: E402
from smartnotice.modeling.applicability_model import (  # noqa: E402
    ApplicabilityModel,
    package_run,
)
from smartnotice.modeling.lexicon import load_lexicon  # noqa: E402

LABELS = ["APPLIES", "NOT_APPLIES", "UNCLEAR"]
TOOL = Path(__file__).parents[1] / "tools" / "package_applicability_model.py"


def edit_json(path, **changes):
    value = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(value | changes), encoding="utf-8")


@pytest.fixture(scope="module")
def corpus():
    return make_corpus()


@pytest.fixture(scope="module")
def items(corpus):
    notices, annotations, _, pairs, _ = corpus
    return build_inputs(pairs, notices, annotations, "human")


@pytest.fixture(scope="module")
def fitted(corpus, items):
    lexicon, digest = load_lexicon()
    builder = FeatureBuilder(lexicon).fit(items)
    estimator = lightgbm.LGBMClassifier(
        n_estimators=5, n_jobs=1, min_child_samples=1, random_state=42, verbose=-1
    )
    matrix = builder.transform(items)
    estimator.fit(matrix, [LABELS.index(pair["label"]) for pair in corpus[3]])
    return builder, estimator.booster_, estimator.booster_.predict(matrix, num_threads=1), digest


@pytest.fixture
def expected(fitted):
    return fitted[2]


@pytest.fixture
def run(fitted, tmp_path):
    builder, booster, _, digest = fitted
    path = tmp_path / "run"
    path.mkdir()
    booster.save_model(path / "model.txt")
    documents = {
        "tfidf.json": builder.tfidf_state(),
        "feature_names.json": {"experiments": {}, "final": builder.feature_names},
        "record.json": {
            "run_id": "synthetic-run",
            "git_commit": "0" * 40,
            "git_dirty": False,
            "lexicon_sha256": digest,
            "library_versions": {"lightgbm": lightgbm.__version__},
            "final_fit": {"model_class_order": LABELS},
        },
    }
    for name, value in documents.items():
        (path / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    tau = tmp_path / "tau.json"
    tau.write_text(json.dumps({"models": {"lightgbm": {"tau": 0.9608}}}), encoding="utf-8")
    return SimpleNamespace(path=path, tau=tau)


@pytest.fixture
def packaged(run, tmp_path):
    package_run(run.path, run.tau, tmp_path / "model")
    return tmp_path / "model"


def test_packaged_model_matches_the_fitted_one(packaged, items, expected):
    model = ApplicabilityModel.load(packaged)
    assert model.threshold == 0.9608
    for item, row in zip(items, expected, strict=True):
        assert model.score(item.model_dump()) == pytest.approx(tuple(row), abs=1e-9)


def test_manifest_records_the_training_run(run, tmp_path):
    manifest = package_run(run.path, run.tau, tmp_path / "model")
    assert manifest.run_id == "synthetic-run"
    assert manifest.training_commit == "0" * 40
    assert manifest.library_versions == {"lightgbm": lightgbm.__version__}
    assert set(manifest.files) == {"model.txt", "tfidf.json", "feature_names.json"}


def test_class_order_is_mapped_by_name(run, items, expected, tmp_path):
    edit_json(run.path / "record.json", final_fit={"model_class_order": LABELS[::-1]})
    package_run(run.path, run.tau, tmp_path / "model")
    model = ApplicabilityModel.load(tmp_path / "model")
    row = tuple(expected[0])
    assert len(set(row)) > 1
    assert model.score(items[0].model_dump()) == pytest.approx(row[::-1], abs=1e-9)


@pytest.mark.parametrize("name", ["model.txt", "tfidf.json", "feature_names.json"])
def test_changed_or_missing_file_is_rejected(packaged, name):
    (packaged / name).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match=name):
        ApplicabilityModel.load(packaged)
    (packaged / name).unlink()
    with pytest.raises(ValueError, match=name):
        ApplicabilityModel.load(packaged)


def test_other_lexicon_is_rejected(packaged):
    edit_json(packaged / "manifest.json", lexicon_sha256="0" * 64)
    with pytest.raises(ValueError, match="lexicon"):
        ApplicabilityModel.load(packaged)


@pytest.mark.parametrize(
    "changes", [{"threshold": 0}, {"class_order": ["APPLIES"] * 3}, {"files": {}}]
)
def test_invalid_manifest_is_rejected(packaged, changes):
    edit_json(packaged / "manifest.json", **changes)
    with pytest.raises(ValueError):
        ApplicabilityModel.load(packaged)


def test_missing_manifest_is_rejected(packaged):
    (packaged / "manifest.json").unlink()
    with pytest.raises(ValueError, match="manifest.json"):
        ApplicabilityModel.load(packaged)


@pytest.mark.parametrize("changes", [{"final_fit": None}, {"git_dirty": True}])
def test_packaging_refuses_unfit_or_dirty_runs(run, tmp_path, changes):
    edit_json(run.path / "record.json", **changes)
    with pytest.raises(ValueError, match="run"):
        package_run(run.path, run.tau, tmp_path / "model")
    assert not (tmp_path / "model").exists()


def test_packaging_refuses_existing_output(run, packaged):
    before = {path.name: path.read_bytes() for path in packaged.iterdir()}
    with pytest.raises(ValueError, match="exists"):
        package_run(run.path, run.tau, packaged)
    assert before == {path.name: path.read_bytes() for path in packaged.iterdir()}


def test_verify_command_compares_saved_predictions(packaged, corpus, expected, tmp_path):
    notices, annotations, profiles, pairs, _ = corpus
    split, heldout = tmp_path / "split", tmp_path / "heldout"

    def dump(records):
        return [record.model_dump(mode="json") for record in records]

    write_jsonl(split / "test" / "notices.jsonl", dump(notices[:6]))
    write_jsonl(split / "domain_test" / "notices.jsonl", dump(notices[6:]))
    write_jsonl(
        split / "reference_only_do_not_train_on_test" / "annotations.jsonl",
        dump(annotations),
    )
    write_jsonl(heldout / "profiles.jsonl", dump(profiles))
    keys = [{key: pair[key] for key in ("doc_id", "event_id", "profile_id")} for pair in pairs]
    write_jsonl(heldout / "sample.jsonl", keys[1:])
    predictions = tmp_path / "predictions.jsonl"
    rows = [
        key
        | {
            "model": "lightgbm",
            "seed": 42,
            "probabilities": dict(zip(LABELS, map(float, row), strict=True)),
        }
        for key, row in zip(keys, expected, strict=True)
    ]
    command = [sys.executable, str(TOOL), "verify", "--model", str(packaged)]
    command += ["--split-root", str(split), "--heldout", str(heldout)]
    command += ["--predictions", str(predictions)]

    def verify(saved):
        write_jsonl(predictions, saved)
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8")

    result = verify(rows)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["pairs"] == len(keys) - 1
    changed = [*rows[:-1], rows[-1] | {"probabilities": dict.fromkeys(LABELS, 1 / 3)}]
    assert verify(changed).returncode == 1
    assert verify(rows[:-1]).returncode == 1
