"""Read audience cues and compare them with a profile, without numerical libraries.

The tracker chooses its questions from these cues, so this module must import
without the `ml` extra.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import Literal
from unicodedata import normalize

from smartnotice.modeling.lexicon import Lexicon, fold_text
from smartnotice.schemas import DegreeLevel, Record, StudentStatus


class ApplicabilityInput(Record):
    """Expose the event text, optional span evidence, and profile attributes."""

    doc_id: str
    event_id: str
    profile_id: str
    event_text: str
    audience_texts: list[str] | None
    condition_texts: list[str] | None
    reference_date: date | None
    source_type: Literal["email", "web"]
    cohort: int | None = None
    degree_level: DegreeLevel | None = None
    major: str | None = None
    program: str | None = None
    status: StudentStatus | None = None


_COHORT_YEAR = r"(?:19[0-9]{2}|20[0-9]{2}|1[5-9]|2[0-9]|3[0-5])"
_COHORT_PREFIX = r"(?:k\s*|kh(?:óa|oá)\s+)"
_BOUND = r"trở về trước|về trước|trở đi|trở lên"
_COHORT_CUE = re.compile(
    rf"\b{_COHORT_PREFIX}(?:từ\s+)?(?P<year>{_COHORT_YEAR})\b"
    rf"(?:\s*(?:đến|tới|[-–—])\s*(?:{_COHORT_PREFIX})?(?P<end>{_COHORT_YEAR})\b"
    rf"|\s+(?P<bound>{_BOUND})\b)?"
)
_STUDY_NUMBERS = {
    "nhất": 1,
    "một": 1,
    "hai": 2,
    "ba": 3,
    "tư": 4,
    "bốn": 4,
    "năm": 5,
    "sáu": 6,
    "bảy": 7,
    "tám": 8,
    "chín": 9,
}
_STUDY_CUE = re.compile(
    rf"\bnăm\s+(?:thứ\s+)?(?P<number>[1-9]|{'|'.join(_STUDY_NUMBERS)})\b"
    rf"(?:\s+(?P<bound>{_BOUND})\b)?"
)
_CLASS_CODE = re.compile(r"\blớp\s+(?=[a-z0-9]*[a-z])(?=[a-z0-9]*[0-9])[a-z0-9]+\b")
# Commas stay inside a clause so an exclusion list such as "trừ ... bảo lưu, đình chỉ"
# keeps every listed status excluded.
_CLAUSE_BREAK = re.compile(r"[;.!?\n]|\b(?:nhưng|riêng)\b")
_LIST_BREAK = re.compile(r"[,/&+()]|\b(?:và|hoặc)\b")
# Words that name no restriction of their own beside an excluded major or program.
_EXCLUSION_FILLER = re.compile(
    r"\b(?:các|những|bạn|sinh viên|sv|học viên|người học|thuộc|diện|đối với|cho"
    r"|khoa|chuyên ngành|ngành|chương trình|hệ)\b"
)


@dataclass
class AudienceCues:
    """Hold recognized audience cues, inclusive cohort bounds, and span counts.

    `majors` and `programs` hold included codes only. `unrepresented` also marks an
    exclusion that the profile comparison cannot express.
    """

    cohorts: set[int] = field(default_factory=set)
    cohort_min: int | None = None
    cohort_max: int | None = None
    cohort_unresolved: bool = False
    degrees: set[str] = field(default_factory=set)
    majors: set[str] = field(default_factory=set)
    programs: set[str] = field(default_factory=set)
    statuses: set[str] = field(default_factory=set)
    excluded_statuses: set[str] = field(default_factory=set)
    excluded_majors: set[str] = field(default_factory=set)
    excluded_programs: set[str] = field(default_factory=set)
    all_students: bool = False
    outside_population: bool = False
    unrepresented: bool = False
    condition: bool = False
    absent: bool = False
    n_audience: int = 0
    n_condition: int = 0
    audience_chars: int = 0


def admission_year_for_study_year(year_of_study: int, reference_date: date | None) -> int | None:
    """Convert a positive year of study to an admission year.

    Return None without a reference date or between July 1 and October 15,
    inclusive. January through June uses the preceding academic-year start.
    """
    if year_of_study < 1:
        raise ValueError("Year of study must be positive")
    if reference_date is None or (7, 1) <= (reference_date.month, reference_date.day) <= (10, 15):
        return None
    academic_start = reference_date.year - int(reference_date.month <= 6)
    return academic_start - year_of_study + 1


def study_year_period(texts: list[str], reference_date: date | None) -> tuple[str, int] | None:
    """Return the period in which a study year in `texts` names the same students.

    The period is an academic year, given by its first calendar year. Between July 1
    and October 15 the academic year is unknown, so the period is that interval of the
    calendar year. Return None without a study year or a reference date.
    """
    if reference_date is None or not any(_STUDY_CUE.search(fold_text(text)) for text in texts):
        return None
    start = admission_year_for_study_year(1, reference_date)
    return ("unresolved", reference_date.year) if start is None else ("academic", start)


def _cohort_year(text: str) -> int:
    return int(text) + (2000 if len(text) == 2 else 0)


def _read_cohorts(cues: AudienceCues, texts: list[str], reference_date: date | None) -> None:
    ranges = []
    for text in texts:
        for match in _COHORT_CUE.finditer(text):
            year = _cohort_year(match["year"])
            if end := match["end"]:
                ranges.append(tuple(sorted((year, _cohort_year(end)))))
            elif bound := match["bound"]:
                ranges.append((None, year) if bound.endswith("trước") else (year, None))
            else:
                cues.cohorts.add(year)
        for match in _STUDY_CUE.finditer(text):
            number = match["number"]
            study_year = int(number) if number.isdecimal() else _STUDY_NUMBERS[number]
            year = admission_year_for_study_year(study_year, reference_date)
            if year is None:
                cues.cohort_unresolved = True
            elif bound := match["bound"]:
                # Later years of study correspond to earlier admission years.
                ranges.append((year, None) if bound.endswith("trước") else (None, year))
            else:
                cues.cohorts.add(year)
    if ranges:
        lower, upper = zip(*ranges, strict=True)
        cues.cohort_min = None if None in lower else min(lower)
        cues.cohort_max = None if None in upper else max(upper)
        # Opposite open ranges, such as "K22 trở đi" and "K19 về trước", have no
        # single enclosing range; keep the cohort mention without inventing bounds.
        if cues.cohort_min is None and cues.cohort_max is None:
            cues.cohort_unresolved = True


@lru_cache
def _surface_pattern(forms: tuple[str, ...]) -> re.Pattern[str]:
    if not forms:
        return re.compile(r"(?!)")
    alternatives = "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)")


def _has_form(forms: list[str], texts: list[str]) -> bool:
    pattern = _surface_pattern(tuple(forms))
    return any(pattern.search(text) for text in texts)


def _split_exclusions(clause: str, exclusion: re.Pattern[str]) -> tuple[list[str], list[str]]:
    """Return the included and excluded parts of a clause.

    An exclusion runs to the end of its clause, or to the bracket that closes it.
    """
    included, excluded = [], []
    while marker := exclusion.search(clause):
        before, end = clause[: marker.start()], len(clause)
        if before.count("(") > before.count(")"):
            closing = clause.find(")", marker.end())
            end = end if closing < 0 else closing
        included.append(before)
        excluded.append(clause[marker.end() : end])
        clause = clause[end:]
    return [*included, clause], excluded


def _read_excluded_codes(cues: AudienceCues, excluded: list[str], lexicon: Lexicon) -> None:
    """Read excluded majors and programs, and mark every other exclusion unrepresented.

    A list item counts only when it names one code and nothing else. `K23 khoa Hóa học`
    excludes some chemistry students, so it must not conflict with all of them. Statuses
    have their own cues, and excluded staff or parents do not restrict students.
    """
    elsewhere = [form for forms in lexicon.statuses.values() for form in forms]
    elsewhere += lexicon.outside_population
    markers = _surface_pattern(tuple(lexicon.exclusion))
    for item in (item for text in excluded for item in _LIST_BREAK.split(text)):
        if _has_form(elsewhere, [item]):
            continue
        rest = _EXCLUSION_FILLER.sub(" ", markers.sub(" ", item))
        named = []
        for codes, target in (
            (lexicon.majors, cues.excluded_majors),
            (lexicon.programs, cues.excluded_programs),
        ):
            for code, forms in codes.items():
                if _has_form(forms, [item]):
                    named.append((target, code))
                    rest = _surface_pattern(tuple(forms)).sub(" ", rest)
        if len(named) == 1 and not re.search(r"\w", rest):
            target, code = named[0]
            target.add(code)
        elif named or re.search(r"\w", rest):
            cues.unrepresented = True


def extract_audience_cues(item: ApplicabilityInput, lexicon: Lexicon) -> AudienceCues:
    """Recognize NFC Vietnamese cues in the supplied spans or event text.

    Counts and character length describe linked spans. Event-text-only mode
    has zero linked spans. Year-of-study cues keep missing dates unresolved.
    Words such as `trừ` exclude what follows them, so a cohort, degree, major or
    program named there is never an included one.
    """
    audiences = item.audience_texts or []
    conditions = item.condition_texts or []
    texts = [item.event_text] if item.audience_texts is None else audiences
    condition_texts = [item.event_text] if item.condition_texts is None else conditions
    folded = [fold_text(text) for text in texts]
    exclusion = _surface_pattern(tuple(lexicon.exclusion))
    included, excluded = [], []
    for text in texts:
        for clause in _CLAUSE_BREAK.split(normalize("NFC", text.casefold())):
            kept, dropped = _split_exclusions(fold_text(clause), exclusion)
            included += kept
            excluded += dropped
    cues = AudienceCues(
        n_audience=len(audiences),
        n_condition=len(conditions),
        audience_chars=sum(map(len, audiences)),
        condition=_has_form(lexicon.condition, [fold_text(text) for text in condition_texts]),
    )
    _read_cohorts(cues, included, item.reference_date)
    cues.statuses = {code for code, forms in lexicon.statuses.items() if _has_form(forms, included)}
    cues.excluded_statuses = {
        code for code, forms in lexicon.statuses.items() if _has_form(forms, excluded)
    }
    cues.degrees = {code for code, forms in lexicon.degrees.items() if _has_form(forms, included)}
    if "graduate" in cues.degrees:
        cues.degrees.remove("graduate")
        cues.degrees.update(("master", "doctoral"))
    cues.majors = {code for code, forms in lexicon.majors.items() if _has_form(forms, included)}
    cues.programs = {code for code, forms in lexicon.programs.items() if _has_form(forms, included)}
    cues.outside_population = _has_form(lexicon.outside_population, folded) and not _has_form(
        lexicon.student_terms, folded
    )
    cues.all_students = not cues.outside_population and _has_form(lexicon.all_students, folded)
    cues.unrepresented = _has_form(lexicon.unrepresented, folded) or any(
        _CLASS_CODE.search(text) for text in folded
    )
    _read_excluded_codes(cues, excluded, lexicon)
    cues.absent = not (
        cues.cohorts
        or cues.cohort_min is not None
        or cues.cohort_max is not None
        or cues.cohort_unresolved
        or cues.degrees
        or cues.majors
        or cues.programs
        or cues.statuses
        or cues.excluded_statuses
        or cues.excluded_majors
        or cues.excluded_programs
        or cues.all_students
        or cues.outside_population
        or cues.unrepresented
    )
    return cues


def _comparison(mentioned: bool, known: bool, match: bool, conflict: bool) -> dict[str, float]:
    return {
        "mentioned": float(mentioned),
        "profile_known": float(known),
        "match": float(match),
        "conflict": float(conflict),
        "required_but_unknown": float(mentioned and not known),
    }


def _code_comparison(
    values: set[str], actual: str | None, excluded: set[str] | None = None
) -> dict[str, float]:
    mentioned = bool(values or excluded)
    known = actual is not None and bool(fold_text(actual))
    match = (
        known
        and mentioned
        and (not values or any(fold_text(actual) == fold_text(value) for value in values))
        and not any(fold_text(actual) == fold_text(value) for value in excluded or ())
    )
    return _comparison(mentioned, known, match, mentioned and known and not match)


def cross_features(cues: AudienceCues, item: ApplicabilityInput) -> dict[str, float]:
    """Compare each profile attribute with the recognized audience cues.

    Cohort distance is in years to the closest cue or bound. Distance defaults
    to zero when no comparison is possible. Known and mentioned flags identify
    those cases, and unresolved study years never create a conflict by themselves.
    """
    year = item.cohort
    lower, upper = cues.cohort_min, cues.cohort_max
    endpoints = cues.cohorts | {bound for bound in (lower, upper) if bound is not None}
    below = year is not None and lower is not None and year < lower
    above = year is not None and upper is not None and year > upper
    in_range = (
        year is not None and (lower is not None or upper is not None) and not (below or above)
    )
    cohort_match = year in cues.cohorts or in_range
    excluded_status = item.status in cues.excluded_statuses
    comparisons = {
        "cohort": _comparison(
            bool(endpoints) or cues.cohort_unresolved,
            year is not None,
            cohort_match,
            bool(endpoints) and year is not None and not cohort_match,
        ),
        "degree_level": _code_comparison(cues.degrees, item.degree_level),
        "major": _code_comparison(cues.majors, item.major, cues.excluded_majors),
        "program": _code_comparison(cues.programs, item.program, cues.excluded_programs),
        "status": _code_comparison(cues.statuses, item.status, cues.excluded_statuses),
    }
    mentioned = sum(values["mentioned"] for values in comparisons.values())
    matched = sum(values["match"] for values in comparisons.values())
    features = {
        f"{field}_{name}": value
        for field, values in comparisons.items()
        for name, value in values.items()
    }
    features.update(
        cohort_in_range=float(in_range),
        cohort_below_min=float(below),
        cohort_above_max=float(above),
        cohort_distance=float(
            min((abs(year - endpoint) for endpoint in endpoints), default=0)
            if year is not None
            else 0
        ),
        excluded_status_hit=float(excluded_status),
        any_conflict=float(any(values["conflict"] for values in comparisons.values())),
        all_mentioned_match=float(mentioned > 0 and matched == mentioned),
        n_mentioned=mentioned,
        n_required_unknown=sum(values["required_but_unknown"] for values in comparisons.values()),
    )
    return features
