"""Define the public JSON contract shared by the tracker and its clients."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints
from smartnotice.schemas import Applicability, Argument, DegreeLevel, Record, Span, StudentStatus

Source = Literal["web", "email"]
ErrorCode = Literal[
    "session_required",
    "not_found",
    "method_not_allowed",
    "conflict",
    "session_full",
    "too_large",
    "invalid_input",
    "no_events",
    "model_invalid_output",
    "model_unavailable",
    "busy",
    "internal",
]
Status = Literal["open", "done", "cancelled"]
Stream = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_-]{1,64}$")]
Year = Annotated[int, Field(strict=True, ge=1900, le=2100)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class SessionRequest(Record):
    """Set demo to preload the two synthetic feeds."""

    demo: bool = False


class Session(Record):
    """Return the bearer secret once and the idle timeout in seconds."""

    token: str
    idle_seconds: int


class WebInput(Record):
    """Submit extracted page text and an optional verified publication date."""

    kind: Literal["web"]
    stream: Stream
    text: str = Field(min_length=1, max_length=16000)
    reference_date: date | None = None


class MailInput(Record):
    """Submit base64 MIME bytes with a local consent reference for this import."""

    kind: Literal["email"]
    stream: Stream
    eml: str = Field(min_length=1, max_length=700000)
    consent_ref: Code


NoticeInput = Annotated[WebInput | MailInput, Field(discriminator="kind")]


class Student(Record):
    """Store only the optional profile attributes available to the classifier."""

    cohort: Year | None = None
    degree_level: DegreeLevel | None = None
    major: Code | None = None
    program: Code | None = None
    status: StudentStatus | None = None


class Decision(Record):
    """Identify the decision provider and its optional winning probability."""

    label: Applicability
    provider: str
    confidence: float | None = Field(default=None, ge=0, le=1)


class Question(Record):
    """Ask for an admission year only when the event mentions a cohort."""

    field: Literal["cohort"] = "cohort"
    prompt: str


class Answer(Record):
    """Answer a pending question on the displayed event version."""

    version: int = Field(ge=1)
    field: Literal["cohort"]
    value: Year


class Edit(Record):
    """Edit the current task status or override the display deadline."""

    version: int = Field(ge=1)
    status: Status | None = None
    due: date | None = None


class Fields(Record):
    """Expose comparable fields for a single revision of an academic task."""

    action: str
    audience: list[str]
    channel: list[str]
    conditions: list[str]
    documents: list[str]
    due: date | None
    inferred: bool
    status: Status = "open"


class Summary(Fields):
    """Include the applicability result in a change record."""

    doc_id: str
    source: Source
    due_edited: bool
    decision: Decision


class Evidence(Fields):
    """Keep evidence offsets in Unicode code points into the full prepared text."""

    id: str
    version: int
    source: Source
    stream: Stream
    doc_id: str
    reference_date: date | None
    text: str
    spans: list[Span]
    arguments: list[Argument]
    event_text: str
    synthetic: bool
    privacy_review_required: bool
    extractor: str
    due_edited: bool = False


class Task(Evidence):
    """Show the current assessment separately from the source evidence."""

    decision: Decision
    question: Question | None


class Change(Record):
    """Record one ordered transition with its previous and current values."""

    seq: int
    at: datetime
    event_id: str
    version: int
    kind: Literal["created", "revised", "edited", "reassessed"]
    before: Summary | None
    after: Summary


class Board(Record):
    """Return the current profile, dated then undated tasks, and ordered history."""

    profile: Student
    events: list[Task]
    changes: list[Change]
    pending_feeds: list[Source]


class Error(Record):
    """Describe a failed operation without echoing submitted content.

    Branch on code. The detail text is for display and can change.
    """

    code: ErrorCode
    detail: str
