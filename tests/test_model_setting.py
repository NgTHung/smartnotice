import sys

import pytest
from applicability_fixture import fitted, make_package
from smartnotice.app.decisions import LightGBMAdapter, demo_decision, predictor_from_env

SETTING = "SMARTNOTICE_APPLICABILITY_MODEL"


@pytest.fixture
def packaged(tmp_path):
    pytest.importorskip("sklearn")
    pytest.importorskip("lightgbm")
    return make_package(tmp_path)


@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_model_uses_demo_rules(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(SETTING, raising=False)
    else:
        monkeypatch.setenv(SETTING, value)
    assert predictor_from_env() is demo_decision


def test_valid_directory_scores_with_its_threshold(monkeypatch, packaged):
    monkeypatch.setenv(SETTING, str(packaged))
    predictor = predictor_from_env()
    assert isinstance(predictor, LightGBMAdapter)
    assert predictor.threshold == 0.9608
    decision = predictor(fitted().items[0].model_dump())
    assert decision.provider == "lightgbm"
    assert decision.confidence == pytest.approx(max(fitted().expected[0]), abs=1e-9)


def test_invalid_directory_stops_startup(monkeypatch, tmp_path):
    pytest.importorskip("lightgbm")
    monkeypatch.setenv(SETTING, str(tmp_path / "missing"))
    with pytest.raises(ValueError, match=f"{SETTING}.*manifest.json"):
        predictor_from_env()


def test_missing_extra_is_named(monkeypatch, tmp_path):
    monkeypatch.setenv(SETTING, str(tmp_path))
    monkeypatch.setitem(sys.modules, "lightgbm", None)
    monkeypatch.delitem(sys.modules, "smartnotice.modeling.applicability_model", raising=False)
    with pytest.raises(ValueError, match="ml extra"):
        predictor_from_env()
