"""Choose the one question that can help decide whether a task applies."""

from functools import lru_cache

from smartnotice.modeling.audience_cues import (
    ApplicabilityInput,
    cross_features,
    extract_audience_cues,
)
from smartnotice.modeling.lexicon import Lexicon, fold_text, load_lexicon

from .contracts import Evidence, Option, ProfileField, Question, Student


def _options(**labels: str) -> list[Option]:
    return [Option(value=value, label=label) for value, label in labels.items()]


PROFILE_OPTIONS: dict[ProfileField, list[Option]] = {
    "degree_level": _options(undergraduate="Đại học", master="Thạc sĩ", doctoral="Tiến sĩ"),
    "major": _options(
        CNTT="Công nghệ thông tin",
        HOA_HOC="Hóa học",
        KTMT="Kỹ thuật máy tính",
        TTNT="Trí tuệ nhân tạo",
        TCNH="Tài chính - Ngân hàng",
        OTHER="Khác",
    ),
    "program": _options(
        TCTA="Tăng cường tiếng Anh",
        CLC="Chất lượng cao",
        VIET_PHAP="Việt - Pháp",
        TIEN_TIEN="Tiên tiến",
        DAI_TRA="Đại trà",
        DE_AN="Đề án",
        CHUAN="Chuẩn",
        OTHER="Khác",
    ),
    "status": _options(
        active="Đang học",
        on_leave="Bảo lưu",
        suspended="Đình chỉ học tập",
        defended="Đã bảo vệ",
        graduated="Đã tốt nghiệp",
    ),
}
_PROMPTS: dict[ProfileField, str] = {
    "cohort": "Bạn nhập học năm nào?",
    "degree_level": "Bạn đang học bậc nào?",
    "major": "Bạn học ngành nào?",
    "program": "Bạn học chương trình nào?",
    "status": "Tình trạng học tập của bạn là gì?",
}


@lru_cache(maxsize=1)
def _lexicon() -> Lexicon:
    return load_lexicon()[0]


def _confirm(task: Evidence) -> Question:
    lines = ["Thông báo không nêu đối tượng."]
    if task.audience:
        lines = [f'Thông báo ghi: "{"; ".join(task.audience)}"']
    if task.conditions:
        lines.append(f'Điều kiện: "{"; ".join(task.conditions)}"')
    lines.append("Việc này có áp dụng cho bạn không?")
    return Question(
        field="applies",
        prompt="\n".join(lines),
        options=_options(yes="Có", no="Không", unsure="Chưa chắc"),
    )


def choose_question(task: Evidence, row: dict) -> Question:
    """Ask for the first missing profile field the notice names, else ask to confirm.

    `row` is the model input for the task. A profile that already conflicts with the
    notice goes to the confirmation, because another profile field cannot help. The
    admission year is not asked when the notice gives only a study year that cannot
    be converted.
    """
    item = ApplicabilityInput.model_validate(row)
    cues = extract_audience_cues(item, _lexicon())
    features = cross_features(cues, item)
    if features["any_conflict"]:
        return _confirm(task)
    comparable = cues.cohorts or cues.cohort_min is not None or cues.cohort_max is not None
    for field, prompt in _PROMPTS.items():
        if field == "cohort" and not comparable:
            continue
        if features[f"{field}_required_but_unknown"]:
            return Question(field=field, prompt=prompt, options=PROFILE_OPTIONS.get(field, []))
    return _confirm(task)


def _code(value: str | None, codes: dict[str, list[str]]) -> str | None:
    if value is None:
        return None
    folded = fold_text(value)
    for code, forms in codes.items():
        if folded == fold_text(code) or folded in forms:
            return code
    return value


def normalize_profile(profile: Student) -> Student:
    """Replace a known major or program name with the code the model compares.

    Text outside the lexicon stays as entered.
    """
    return profile.model_copy(
        update={
            "major": _code(profile.major, _lexicon().majors),
            "program": _code(profile.program, _lexicon().programs),
        }
    )
