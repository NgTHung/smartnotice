"""Check the audience cues that the tracker needs without the model dependencies."""

import subprocess
import sys

import pytest
from smartnotice.modeling.audience_cues import (
    ApplicabilityInput,
    cross_features,
    extract_audience_cues,
)
from smartnotice.modeling.lexicon import load_lexicon

PROGRAMS = "tất cả sinh viên thuộc các chương trình Chất lượng cao, Tăng cường tiếng Anh"


def test_cues_and_app_load_without_model_libraries():
    code = (
        "import sys, smartnotice.modeling.audience_cues, smartnotice.app.decisions;"
        "assert not {'sklearn', 'scipy', 'lightgbm'} & sys.modules.keys()"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_lexicon_ships_with_the_package():
    lexicon, digest = load_lexicon()
    assert "CNTT" in lexicon.majors
    assert digest == "85b63ba777478027fc2e2446f57cf69e313864873cb217186c1bee3ba9ef76e9"


def read(*audience, **profile):
    """Return the cues of the audience spans and their comparison with a profile."""
    item = ApplicabilityInput(
        doc_id="d",
        event_id="e",
        profile_id="p",
        event_text="",
        audience_texts=list(audience),
        condition_texts=[],
        reference_date=None,
        source_type="web",
        **profile,
    )
    cues = extract_audience_cues(item, load_lexicon()[0])
    return cues, cross_features(cues, item)


@pytest.mark.parametrize(
    ("audience", "majors", "programs"),
    [
        (f"{PROGRAMS} (trừ khoa CNTT)", {"CNTT"}, set()),
        ("Các ngành trừ CNTT, Hóa học", {"CNTT", "HOA_HOC"}, set()),
        ("sinh viên, ngoại trừ sinh viên ngành Công nghệ thông tin", {"CNTT"}, set()),
        ("sinh viên trừ chương trình CLC và TCTA", set(), {"CLC", "TCTA"}),
    ],
)
def test_an_excluded_major_or_program_is_not_an_included_one(audience, majors, programs):
    cues, _ = read(audience)
    assert (cues.excluded_majors, cues.excluded_programs) == (majors, programs)
    assert not cues.majors & majors and not cues.programs & programs
    assert not cues.unrepresented and not cues.absent


@pytest.mark.parametrize(
    ("major", "match", "conflict", "unknown"),
    [("CNTT", 0, 1, 0), ("HOA_HOC", 1, 0, 0), ("OTHER", 1, 0, 0), (None, 0, 0, 1)],
)
def test_an_exclusion_conflicts_only_with_the_excluded_major(major, match, conflict, unknown):
    _, features = read(f"{PROGRAMS} (trừ khoa CNTT)", "K2025", cohort=2025, major=major)
    assert features["major_match"] == match
    assert features["major_conflict"] == features["any_conflict"] == conflict
    assert features["major_required_but_unknown"] == unknown


def test_an_excluded_program_conflicts_with_its_students():
    assert read("sinh viên trừ hệ CLC", program="CLC")[1]["program_conflict"] == 1
    assert read("sinh viên trừ hệ CLC", program="TCTA")[1]["program_match"] == 1


def test_text_after_a_bracketed_exclusion_is_included():
    cues, _ = read("sinh viên (trừ khoa CNTT) chương trình CLC, K24")
    assert cues.excluded_majors == {"CNTT"}
    assert (cues.programs, cues.cohorts) == ({"CLC"}, {2024})
    assert not cues.excluded_programs


@pytest.mark.parametrize(
    "audience",
    [
        "(trừ K23 khoa Hóa học)",
        "Trừ sinh viên khóa 2023 chưa được xét",
        "trừ ngành Hóa học chương trình CLC",
        "trừ học viên cao học ngành Hóa học",
    ],
)
def test_a_narrower_exclusion_stays_open(audience):
    """Excluding K23 chemistry students says nothing firm about other chemistry students."""
    cues, features = read(audience, cohort=2023, major="HOA_HOC", program="CLC")
    assert cues.unrepresented
    assert not (cues.cohorts or cues.majors or cues.programs or cues.degrees)
    assert not (cues.excluded_majors or cues.excluded_programs)
    assert features["n_mentioned"] == 0


def test_an_unknown_name_in_an_exclusion_list_stays_open():
    cues, _ = read("Tất cả các ngành (Trừ Toán và CNTT)")
    assert cues.excluded_majors == {"CNTT"}
    assert cues.unrepresented


@pytest.mark.parametrize("audience", ["sinh viên trừ diện bảo lưu", "trừ phụ huynh, giảng viên"])
def test_excluded_statuses_and_staff_stay_represented(audience):
    assert not read(audience)[0].unrepresented
