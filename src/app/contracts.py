"""Define the public JSON contract shared by the tracker and its clients."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints
from smartnotice.schemas import Applicability, Argument, DegreeLevel, Record, Span, StudentStatus

Source = Literal["web", "email"]
ErrorCode = Literal[
    "session_required",
    "login_required",
    "invalid_credentials",
    "too_many_attempts",
    "not_found",
    "method_not_allowed",
    "conflict",
    "session_full",
    "too_large",
    "rate_limited",
    "invalid_input",
    "page_rejected",
    "page_unavailable",
    "no_events",
    "model_invalid_output",
    "model_unavailable",
    "busy",
    "storage_unavailable",
    "internal",
]
Status = Literal["open", "done", "cancelled"]
SourceStatus = Literal["scheduled", "postponed", "cancelled"]
DateField = Literal["due", "start", "event_date"]
Alert = Literal[
    "earlier", "later", "postponed", "cancelled", "resumed", "removed", "edit_overridden"
]
EventId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{20}$")]
Stream = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_-]{1,64}$")]
FeedState = Literal["starting", "ok", "stale", "error", "blocked"]
Year = Annotated[int, Field(strict=True, ge=1900, le=2100)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class LoginRequest(Record):
    """Submit the credentials of an account created by an operator."""

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128, repr=False)


class Login(Record):
    """Return the login token once and its remaining lifetime in seconds."""

    token: str
    expires_in: int


class SessionRequest(Record):
    """Set demo to preload the two synthetic feeds, or key to reopen a saved workspace.

    Set replaces to the token of an open session to close it when the new one opens.
    That session then does not count toward the session limits.
    """

    demo: bool = False
    key: str | None = Field(default=None, min_length=16, max_length=64)
    replaces: str | None = Field(default=None, min_length=1, max_length=64, repr=False)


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


class UrlInput(Record):
    """Submit the address of a page from a source that this server follows.

    The server reads the page and derives the stream from its address, so submitting
    a changed page again revises its tasks.
    """

    kind: Literal["url"]
    url: str = Field(min_length=1, max_length=2000)


NoticeInput = Annotated[WebInput | MailInput, Field(discriminator="kind")]
Submission = Annotated[WebInput | MailInput | UrlInput, Field(discriminator="kind")]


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
    """Edit the current task status or override displayed dates.

    A corrected date stays until the source changes that same date.
    """

    version: int = Field(ge=1)
    status: Status | None = None
    due: date | None = None
    start: date | None = None
    event_date: date | None = None


class Ack(Record):
    """Name the displayed event version for an acknowledgement or dismissal."""

    version: int = Field(ge=1)


class Merge(Record):
    """Fold the displayed event into another event that it updates."""

    version: int = Field(ge=1)
    into: EventId


class Suggestion(Record):
    """Point to an existing event whose action closely matches a new event."""

    event_id: str
    action: str


class Basis(Record):
    """Keep an earlier notice that supplies audience, channel, condition or document spans.

    A short follow-up notice may repeat only the action and a new date. Offsets in
    `spans` index `text` of the earlier notice in Unicode code points.
    """

    doc_id: str
    text: str
    spans: list[Span]


class SourceDate(Record):
    """Keep the date a notice stated, or None when the wording stays unresolved."""

    date: date | None
    inferred: bool = False


class Fields(Record):
    """Expose comparable fields for a single revision of an academic task.

    `due`, `start` and `event_date` come from `DEADLINE`, `START` and
    `EVENT_TIME` arguments unless the user corrected them. `source_status` comes
    from the notice; `status` comes from the user.
    """

    action: str
    audience: list[str]
    channel: list[str]
    conditions: list[str]
    documents: list[str]
    due: date | None = None
    start: date | None = None
    event_date: date | None = None
    inferred: bool
    source_status: SourceStatus = "scheduled"
    status: Status = "open"


class Summary(Fields):
    """Include the source, evidence sentence and applicability result in a change record."""

    doc_id: str
    source: Source
    reference_date: date | None = None
    event_text: str = ""
    edited: list[DateField] = []
    decision: Decision


class Evidence(Fields):
    """Keep evidence offsets in Unicode code points into the full prepared text.

    `source_dates` holds the dates the school last stated, so a user correction can
    be compared with the next notice. `merged_streams` names the other streams that
    revise this task.
    """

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
    edited: list[DateField] = []
    basis: Basis | None = None
    status_text: str | None = None
    attention: list[Alert] = []
    suggestion: Suggestion | None = None
    merged: list[str] = []
    merged_streams: list[Stream] = []
    source_dates: dict[DateField, SourceDate] = {}


class Task(Evidence):
    """Show the current assessment separately from the source evidence."""

    decision: Decision
    question: Question | None


class Change(Record):
    """Record one ordered transition with its previous and current values.

    An `ignored` change keeps the current version and shows an older notice in
    `after` without applying it.
    """

    seq: int
    at: datetime
    event_id: str
    version: int
    kind: Literal["created", "revised", "edited", "reassessed", "ignored", "merged"]
    before: Summary | None
    after: Summary
    alerts: list[Alert] = []


class Board(Record):
    """Return the current profile, dated then undated tasks, and ordered history.

    `calendar` holds the subscription path after the user saves the workspace.
    """

    profile: Student
    events: list[Task]
    changes: list[Change]
    pending_feeds: list[Source]
    calendar: str | None = None


class CalendarLink(Record):
    """Return the subscription path and, once at creation, the workspace key."""

    path: str
    key: str | None = None


class Snapshot(Record):
    """Persist one saved workspace without raw source bytes or consent references.

    `latest` maps a stream to the raw hash of its last committed notice. Workspaces
    saved before that field existed load without it.
    """

    profile: Student
    events: list[Task]
    changes: list[Change]
    seen: list[tuple[str, Source, str, date | None]]
    aliases: dict[str, str]
    latest: dict[str, str] = {}
    pending: list[Source]


class SchoolSource(Record):
    """Report how the last check of one followed school listing went.

    `stale` keeps earlier notices after a failed check, while `error` has none.
    `blocked` means that robots rules exclude the site. `code` names the failure.
    `skipped` counts listed pages without a usable text by reason. No page is read
    before `paused_until`, because the site asked for a pause or its robots.txt could not
    be reached.
    """

    id: str
    institution: str
    listing_url: str
    state: FeedState
    code: str | None
    last_success: datetime | None
    notices: int
    skipped: dict[str, int]
    paused_until: datetime | None


class SchoolNotice(Record):
    """Point to one public notice without its text.

    The title is redacted automatically and no person reviewed it. `published` is an
    unverified date from the page. `revision` rises when the title or the prepared
    text changes, but not when only a date does. `removed` means that the site no
    longer serves the page.
    """

    id: Stream
    title: str
    url: str
    published: date | None
    date_status: Literal["unverified", "missing", "invalid", "conflict"]
    warnings: list[str]
    revision: int
    changed_at: datetime
    checked_at: datetime
    removed: bool


class Error(Record):
    """Describe a failed operation without echoing submitted content.

    Branch on code. The detail text is for display and can change.
    """

    code: ErrorCode
    detail: str
