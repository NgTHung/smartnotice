import pytest
from pydantic import ValidationError
from smartnotice.app.contracts import Answer, Decision, Evidence, Student
from smartnotice.app.decisions import LightGBMAdapter, assess
from smartnotice.app.questions import PROFILE_OPTIONS, normalize_profile
from smartnotice.modeling.lexicon import load_lexicon


def evidence(**changes) -> Evidence:
    """Return a synthetic web task for K24 with the given fields replaced."""
    values = {
        "id": "0" * 20,
        "version": 1,
        "source": "web",
        "stream": "course",
        "doc_id": "synthetic",
        "reference_date": None,
        "text": "Đăng ký học phần",
        "spans": [],
        "arguments": [],
        "event_text": "Đăng ký học phần",
        "synthetic": True,
        "privacy_review_required": True,
        "extractor": "test",
        "action": "Đăng ký học phần",
        "audience": ["K24"],
        "channel": [],
        "conditions": [],
        "documents": [],
        "inferred": False,
    }
    return Evidence(**values | changes)


def fixed(*scores):
    return LightGBMAdapter(lambda row: scores, threshold=0.9608)


@pytest.mark.parametrize(
    ("scores", "label", "lean"),
    [
        ((0.9608, 0.0192, 0.02), "APPLIES", None),
        ((0.02, 0.97, 0.01), "NOT_APPLIES", None),
        ((0.96, 0.02, 0.02), "UNCLEAR", "APPLIES"),
        ((0.02, 0.96, 0.02), "UNCLEAR", "NOT_APPLIES"),
        ((0.3, 0.1, 0.6), "UNCLEAR", None),
        ((0.45, 0.45, 0.1), "UNCLEAR", None),
    ],
)
def test_threshold_and_lean(scores, label, lean):
    decision = fixed(*scores)({})
    assert (decision.label, decision.lean, decision.provider) == (label, lean, "lightgbm")
    assert decision.confidence == max(scores)


@pytest.mark.parametrize("conditions", [[], ["đủ tín chỉ"]])
def test_mail_without_audience_applies_without_the_model(conditions):
    def fail(row):
        raise AssertionError

    mail = evidence(source="email", audience=[], conditions=conditions)
    task = assess(mail, Student(cohort=2021), fail)
    assert (task.decision.label, task.decision.provider) == ("APPLIES", "mail-recipient")
    assert (task.question, task.prediction) == (None, None)


@pytest.mark.parametrize(
    ("scores", "label", "provider"),
    [
        ((0.98, 0.01, 0.01), "APPLIES", "lightgbm"),
        ((0.01, 0.98, 0.01), "NOT_APPLIES", "lightgbm"),
        ((0.01, 0.01, 0.98), "APPLIES", "mail-recipient"),
        ((0.2, 0.7, 0.1), "APPLIES", "mail-recipient"),  # Below the threshold.
    ],
)
def test_mail_applies_unless_the_model_is_sure_that_it_does_not(scores, label, provider):
    mail = evidence(source="email", conditions=["đủ tín chỉ"])
    task = assess(mail, Student(), fixed(*scores))
    assert (task.decision.label, task.decision.provider) == (label, provider)
    assert task.question is None
    scored = fixed(*scores)({})
    assert task.prediction == (scored if provider == "mail-recipient" else None)


def test_the_scorer_result_of_mail_stays_after_the_student_answers():
    mail = evidence(source="email", confirmation="no")
    task = assess(mail, Student(), fixed(0.2, 0.7, 0.1))
    assert (task.decision.label, task.decision.provider) == ("NOT_APPLIES", "student")
    assert (task.prediction.label, task.prediction.lean) == ("UNCLEAR", "NOT_APPLIES")


def test_web_without_audience_uses_the_model():
    task = assess(evidence(audience=[]), Student(), fixed(0.98, 0.01, 0.01))
    assert task.decision.provider == "lightgbm"


@pytest.mark.parametrize(
    ("audience", "profile", "field"),
    [
        (["sinh viên K24"], {}, "cohort"),
        (["sinh viên K24 ngành CNTT"], {}, "cohort"),
        (["sinh viên K24 ngành CNTT"], {"cohort": 2024}, "major"),
        (["sinh viên K24 ngành CNTT"], {"cohort": 2020}, "applies"),
        (["học viên cao học"], {}, "degree_level"),
        (["sinh viên chất lượng cao"], {}, "program"),
        (["sinh viên trừ diện bảo lưu"], {}, "status"),
        (["sinh viên K24 (trừ khoa CNTT)"], {"major": "HOA_HOC"}, "cohort"),
        (["sinh viên năm nhất"], {}, "applies"),
        (["sinh viên lớp 22CTT1"], {}, "applies"),
        ([], {}, "applies"),
    ],
)
def test_question_order(audience, profile, field):
    task = assess(evidence(audience=audience), Student(**profile), fixed(0.1, 0.1, 0.8))
    assert task.question.field == field


def test_confirmation_copy():
    def ask(**changes):
        return assess(evidence(**changes), Student(cohort=2024), fixed(0.1, 0.1, 0.8)).question

    quoted = ask(audience=["sinh viên Khoa Toán"], conditions=["đủ tín chỉ"])
    assert quoted.prompt == (
        'Thông báo ghi: "sinh viên Khoa Toán"\nĐiều kiện: "đủ tín chỉ"\n'
        "Việc này có áp dụng cho bạn không?"
    )
    assert ask(audience=[]).prompt == (
        "Thông báo không nêu đối tượng.\nViệc này có áp dụng cho bạn không?"
    )
    assert [(o.value, o.label) for o in quoted.options] == [
        ("yes", "Có"),
        ("no", "Không"),
        ("unsure", "Chưa chắc"),
    ]


def test_students_answer_decides_and_keeps_the_prediction():
    model = fixed(0.01, 0.98, 0.01)
    task = assess(evidence(confirmation="yes"), Student(), model)
    assert task.decision == Decision(label="APPLIES", provider="student")
    assert (task.prediction.label, task.prediction.provider) == ("NOT_APPLIES", "lightgbm")
    assert assess(evidence(confirmation="no"), Student(), model).decision.label == "NOT_APPLIES"
    task = assess(evidence(confirmation="unsure"), Student(), fixed(0.1, 0.1, 0.8))
    assert (task.decision.label, task.question, task.prediction) == ("UNCLEAR", None, None)


def test_options_cover_the_lexicon_and_normalize_names():
    lexicon, _ = load_lexicon()
    for field, codes in (("major", lexicon.majors), ("program", lexicon.programs)):
        assert [o.value for o in PROFILE_OPTIONS[field]] == [*codes, "OTHER"]
    profile = normalize_profile(Student(major=" công nghệ  thông tin", program="clc"))
    assert (profile.major, profile.program) == ("CNTT", "CLC")
    assert normalize_profile(Student(major="Toán học")).major == "Toán học"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cohort", 24),
        ("cohort", "2024"),
        ("degree_level", "phd"),
        ("status", "yes"),
        ("applies", "maybe"),
        ("applies", 2024),
        ("major", 2024),
        ("major", " "),
    ],
)
def test_answer_value_must_fit_its_field(field, value):
    with pytest.raises(ValidationError):
        Answer(version=1, field=field, value=value)
