"""Decide whether a task applies and ask when the decision stays open."""

import math
import os
import re
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

from smartnotice.labeling.applicability import match_profile
from smartnotice.schemas import Applicability, AudienceConstraint, Profile

from .checklist import checklist_label
from .contracts import Decision, Evidence, Student, Task
from .errors import model_errors
from .questions import choose_question

Predictor = Callable[[dict], Decision]
LABELS = ("APPLIES", "NOT_APPLIES", "UNCLEAR")
MODEL_SETTING = "SMARTNOTICE_APPLICABILITY_MODEL"


class LightGBMAdapter:
    """Wrap one fitted feature pipeline returning probabilities in LABELS order.

    The injected scorer accepts one allowlisted row. Invalid scores raise ValueError.
    Supply the fitted text transforms with the booster, including its class mapping.
    A firm label whose probability is below `threshold` becomes `UNCLEAR` with `lean`.
    """

    def __init__(self, score: Callable[[dict], Sequence[float]], threshold: float = 0.0):
        self.score = score
        self.threshold = threshold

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
        lean = None
        if label != "UNCLEAR" and best < self.threshold:
            label, lean = "UNCLEAR", label
        return Decision(label=label, provider="lightgbm", confidence=best, lean=lean)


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


def predictor_from_env() -> Predictor:
    """Load the model directory named by SMARTNOTICE_APPLICABILITY_MODEL.

    Return the demo rules when the variable is empty. Raise ValueError when the
    directory or the `ml` extra is unusable, so that the service does not start
    with other rules than the operator asked for.
    """
    value = os.environ.get(MODEL_SETTING, "").strip()
    if not value:
        return demo_decision
    try:
        from smartnotice.modeling.applicability_model import ApplicabilityModel
    except ImportError as exc:
        raise ValueError(f"{MODEL_SETTING} needs the ml extra: uv sync --extra ml") from exc
    try:
        model = ApplicabilityModel.load(Path(value))
    except ValueError as exc:
        raise ValueError(f"{MODEL_SETTING}: {exc}") from exc
    return LightGBMAdapter(model.score, model.threshold)


def stated_on(task: Evidence, label: str) -> date | None:
    """Return the reference date of the notice that states the task's `label` spans."""
    for notice in task.basis:
        if any(span.label == label for span in notice.spans):
            return notice.reference_date
    return task.reference_date


MAIL_RECIPIENT = Decision(label="APPLIES", provider="mail-recipient")


def _submitted_label(task: Evidence, profile: Student) -> Applicability:
    checklist = task.checklist
    if checklist is None or not checklist.submitted or checklist.outdated:
        return "UNCLEAR"
    return checklist_label(checklist, profile)


def assess(task: Evidence, profile: Student, predict: Predictor) -> Task:
    """Decide the task again and attach a question when the decision stays open.

    Mail normally reaches only the students it concerns, so it applies unless the predictor
    says that its audience excludes the student. Mail without an audience applies without a
    call to the predictor. Mail never asks a question, but the student can still answer no.
    `prediction` keeps an unsure predictor's result for mail. The student's own yes or no
    replaces the automatic decision, which moves to `prediction` unless a predictor's
    result is already there. A submitted checklist does the same when its answers settle
    the task. The predictor reads
    a study year in the audience from the date of the notice that states it. A failing
    predictor raises ModelInvalidOutput or ModelUnavailable.
    """
    row = dict(
        doc_id=task.doc_id,
        event_id=task.id,
        profile_id="session",
        event_text=task.event_text,
        audience_texts=task.audience,
        condition_texts=task.conditions,
        reference_date=stated_on(task, "AUDIENCE"),
        source_type=task.source,
        **profile.model_dump(),
    )
    prediction = question = None
    if task.source == "email" and not task.audience:
        decision = MAIL_RECIPIENT
    else:
        with model_errors():
            decision = predict(row)
            if not isinstance(decision, Decision):
                raise TypeError("Expected a Decision")
        if task.source == "email" and decision.label == "UNCLEAR":
            prediction, decision = decision, MAIL_RECIPIENT
    if task.confirmation in ("yes", "no"):
        prediction = prediction or decision
        label = "APPLIES" if task.confirmation == "yes" else "NOT_APPLIES"
        decision = Decision(label=label, provider="student")
    elif (label := _submitted_label(task, profile)) != "UNCLEAR":
        prediction = prediction or decision
        decision = Decision(label=label, provider="student-checklist")
    elif decision.label == "UNCLEAR" and task.confirmation is None:
        question = choose_question(task, row)
    return Task(
        **task.model_dump(include=set(Evidence.model_fields)),
        decision=decision,
        question=question,
        prediction=prediction,
    )
