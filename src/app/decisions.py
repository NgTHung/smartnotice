"""Score event/profile pairs and request only supported missing information."""

import math
import re
from collections.abc import Callable, Sequence

from smartnotice.labeling.applicability import match_profile
from smartnotice.schemas import AudienceConstraint, Profile

from .contracts import Decision, Evidence, Question, Student, Task
from .errors import model_errors

Predictor = Callable[[dict], Decision]
LABELS = ("APPLIES", "NOT_APPLIES", "UNCLEAR")


class LightGBMAdapter:
    """Wrap one fitted feature pipeline returning probabilities in LABELS order.

    The injected scorer accepts one allowlisted row. Invalid scores raise ValueError.
    Supply the fitted text transforms with the booster, including its class mapping.
    """

    def __init__(self, score: Callable[[dict], Sequence[float]]):
        self.score = score

    def __call__(self, row: dict) -> Decision:
        values = list(self.score(row))
        if (
            len(values) != 3
            or any(not 0 <= v <= 1 for v in values)
            or not math.isclose(sum(values), 1.0, abs_tol=1e-5)
        ):
            raise ValueError("Invalid probability vector")
        best = max(values)
        label = LABELS[values.index(best)] if values.count(best) == 1 else "UNCLEAR"
        return Decision(label=label, provider="lightgbm", confidence=best)


def _cohorts(audience: list[str]) -> list[int]:
    text = ", ".join(audience)
    if not re.fullmatch(r"K\d{2}(?:\s*,\s*K\d{2})*", text, re.I):
        return []
    return [2000 + int(y) for y in re.findall(r"\d{2}", text)]


def demo_decision(row: dict) -> Decision:
    """Match exact Kyy lists or the explicit all-student demo phrase only."""
    audience = row["audience_texts"]
    years = _cohorts(audience)
    scope = (
        "listed" if years else "all_students" if audience == ["Tất cả sinh viên"] else "implicit"
    )
    constraint = AudienceConstraint(audience_span_id="demo", scope=scope, cohorts=years)
    label, _ = match_profile(constraint, Profile(profile_id="session", cohort=row["cohort"]))
    if label == "APPLIES" and row["condition_texts"]:
        label = "UNCLEAR"
    return Decision(label=label, provider="demo-rules")


def assess(task: Evidence, profile: Student, predict: Predictor) -> Task:
    """Rescore the task and offer a cohort question if the model abstained.

    A failing predictor raises ModelInvalidOutput or ModelUnavailable.
    """
    row = dict(
        doc_id=task.doc_id,
        event_id=task.id,
        profile_id="session",
        event_text=task.event_text,
        audience_texts=task.audience,
        condition_texts=task.conditions,
        reference_date=task.reference_date,
        source_type=task.source,
        **profile.model_dump(),
    )
    with model_errors():
        decision = predict(row)
        if not isinstance(decision, Decision):
            raise TypeError("Expected a Decision")
    question = None
    if decision.label == "UNCLEAR" and profile.cohort is None and _cohorts(task.audience):
        question = Question(prompt="Bạn nhập học năm nào?")
    return Task(
        **task.model_dump(include=set(Evidence.model_fields)), decision=decision, question=question
    )
