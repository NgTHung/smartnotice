"""Define the public JSON contract shared by the tracker and its clients."""

from datetime import date, datetime
from typing import Annotated, Literal, get_args

from pydantic import Field, StringConstraints, field_validator, model_validator
from smartnotice.schemas import Applicability, Argument, DegreeLevel, Record, Span, StudentStatus

MAX_TEXT = 16000
Source = Literal["web", "email"]
BamibertHost = Literal["worker", "space"]
ErrorCode = Literal[
    "session_required",
    "login_required",
    "registration_closed",
    "invalid_credentials",
    "workspace_required",
    "terms_outdated",
    "agent_revoked",
    "agent_outdated",
    "too_many_attempts",
    "not_found",
    "method_not_allowed",
    "conflict",
    "session_full",
    "history_removed",
    "too_large",
    "rate_limited",
    "invalid_input",
    "page_rejected",
    "page_unavailable",
    "no_events",
    "model_invalid_output",
    "model_unavailable",
    "extraction_timeout",
    "busy",
    "storage_unavailable",
    "internal",
]
Status = Literal["open", "done", "cancelled"]
SourceStatus = Literal["unknown", "scheduled", "postponed", "cancelled"]
DateField = Literal["due", "start", "event_date"]
Alert = Literal[
    "earlier",
    "later",
    "postponed",
    "cancelled",
    "resumed",
    "removed",
    "date_added",
    "edit_overridden",
]
EventId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{20}$")]
Stream = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_-]{1,64}$")]
ProfileField = Literal["cohort", "degree_level", "major", "program", "status"]
Confirmation = Literal["yes", "no", "unsure"]
FeedState = Literal["starting", "ok", "stale", "error", "blocked"]
Year = Annotated[int, Field(strict=True, ge=1900, le=2100)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class LoginRequest(Record):
    """Submit the credentials of a new or existing account."""

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128, repr=False)


class Login(Record):
    """Return the login token once and its remaining lifetime in seconds."""

    token: str
    expires_in: int


class AuthOptions(Record):
    """Report whether the service offers accounts, registration and which storage notice.

    With `checklists`, the service can send the text of a web notice to a language model
    when a user asks for its requirements.
    """

    accounts: bool
    registration: bool
    terms_version: int
    checklists: bool = False


class AccountInfo(Record):
    """Name the account and report whether it accepted the storage notice."""

    username: str
    workspace: bool


class PasswordConfirmation(Record):
    """Repeat the password before the account is deleted."""

    password: str = Field(min_length=1, max_length=128, repr=False)


class StorageConsent(Record):
    """Accept the version of the storage notice that the user has read."""

    terms_version: int = Field(ge=1)


class PairingCode(Record):
    """Return a one-time code and its remaining lifetime in seconds."""

    code: str = Field(max_length=20, repr=False)
    expires_in: int


class PairRequest(Record):
    """Submit a one-time code and a computer name without control characters."""

    code: str = Field(max_length=20, repr=False)
    name: str = Field(min_length=1, max_length=40, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$")


class AgentToken(Record):
    """Return the paired computer's bearer token once."""

    token: str = Field(min_length=1, repr=False)


class PairedComputer(Record):
    """Show a paired computer's name and UTC times, with no upload time before its first."""

    id: str
    name: str
    paired: datetime
    last_upload: datetime | None


class MailUpload(Record):
    """Hold everything that an upload contains.

    `reference_date` comes from the mail header. `stream` is a keyed hash of the
    thread root, so only this computer can link it to a message ID. Automatic
    redaction does not find every identifier.
    """

    text: str = Field(min_length=1, max_length=MAX_TEXT, repr=False)
    notice_title: str | None = Field(
        default=None, max_length=512, repr=False, exclude_if=lambda value: value is None
    )
    redaction_count: int = Field(ge=0)
    reference_date: date | None
    stream: Stream
    parser_warnings: list[
        Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,64}(:[A-Z][A-Za-z0-9]{1,63})?$")]
    ] = Field(max_length=20)
    filter_version: int


class MailReceipt(Record):
    """Return the number of tasks changed by an agent upload."""

    changed: int


class AgentStatus(Record):
    """Name the computer and show the UTC deletion date in the workspace's last 30 days."""

    name: str
    deletes_on: date | None


class WorkspaceKey(Record):
    """Name a workspace that an earlier version saved under a key."""

    key: str = Field(min_length=16, max_length=64, repr=False)


class DemoRequest(Record):
    """Open a demo with the two synthetic feeds, or an empty one.

    Set replaces to the token of an open demo to close it when the new one opens.
    That demo then does not count toward the limits.
    """

    empty: bool = False
    replaces: str | None = Field(default=None, min_length=1, max_length=64, repr=False)


class Demo(Record):
    """Return the token of a temporary workspace once and its idle timeout in seconds."""

    token: str
    idle_seconds: int


class WebInput(Record):
    """Submit extracted page text and an optional verified publication date."""

    kind: Literal["web"]
    use_bamibert: bool = Field(default=False, strict=True)
    preserve_extractor: bool = Field(default=False, strict=True)
    stream: Stream
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    reference_date: date | None = None


class MailInput(Record):
    """Submit base64 MIME bytes with a local consent reference for this import.

    Without a stream the server derives one from the bytes, so the same mail is added
    once. Set use_bamibert to send the redacted text to a configured BamiBERT host. The
    default uses the local extractor, which reads only the structured demo format.
    """

    kind: Literal["email"]
    use_bamibert: bool = Field(default=False, strict=True)
    stream: Stream | None = None
    eml: str = Field(min_length=1, max_length=700000)
    consent_ref: Code


class UrlInput(Record):
    """Submit the address of a page from a source that this server follows.

    The server reads the page and derives the stream from its address, so submitting
    a changed page again revises its tasks. Set use_bamibert to send the redacted
    text to a configured BamiBERT host. The default uses the local extractor.
    Automated submissions add worker_only, which refuses the notice instead of
    spending the small quota of the Hugging Face Space.
    """

    kind: Literal["url"]
    use_bamibert: bool = Field(default=False, strict=True)
    worker_only: bool = Field(default=False, strict=True)
    url: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _worker_only_needs_bamibert(self):
        if self.worker_only and not self.use_bamibert:
            raise ValueError("worker_only requires use_bamibert")
        return self


NoticeInput = Annotated[WebInput | MailInput, Field(discriminator="kind")]
Submission = Annotated[WebInput | MailInput | UrlInput, Field(discriminator="kind")]


class Student(Record):
    """Store only the optional profile attributes available to the classifier."""

    cohort: Year | None = None
    degree_level: DegreeLevel | None = None
    major: Code | None = None
    program: Code | None = None
    status: StudentStatus | None = None


class Option(Record):
    """Offer one selectable value with its display text."""

    value: str
    label: str


class Decision(Record):
    """Identify the decision provider and its optional winning probability.

    `lean` names the more likely firm label when the model abstained because its
    confidence was below the threshold.
    """

    label: Applicability
    provider: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    lean: Literal["APPLIES", "NOT_APPLIES"] | None = None


class Question(Record):
    """Ask for one missing profile field, or whether the task applies.

    An empty `options` list means that the answer is typed.
    """

    field: ProfileField | Literal["applies"]
    prompt: str
    options: list[Option] = []


class ProfileRule(Record):
    """State a requirement on one profile field, with the terms of `AudienceConstraint`.

    Cohorts are admission years, given as a list or as inclusive bounds.
    """

    degree_levels: list[DegreeLevel] = []
    cohorts: list[Year] = []
    cohort_min: Year | None = None
    cohort_max: Year | None = None
    majors: list[str] = []
    programs: list[str] = []
    statuses: list[StudentStatus] = []
    excluded_statuses: list[StudentStatus] = []


class ChecklistItem(Record):
    """Ask whether the student meets one requirement of a notice.

    `quote` equals the text of notice `doc_id` from `start` to `end`, in Unicode code
    points. `expects` is the answer that meets the requirement. `profile` lets the
    profile answer instead of the student.
    """

    id: str
    quote: str
    question: str
    expects: Literal["yes", "no"]
    profile: ProfileRule | None = None
    doc_id: str
    start: int
    end: int


class Checklist(Record):
    """Hold the questions that a language model wrote for one task, and the answers.

    Each route lists the items of one complete way to qualify. The checklist decides
    the task only while `submitted` is true. `outdated` means that the notice changed:
    the answers then only carry over to equal questions of the next checklist.
    """

    id: EventId
    items: list[ChecklistItem]
    routes: list[list[str]]
    answers: dict[str, Confirmation] = {}
    submitted: bool = False
    outdated: bool = False
    model: str
    prompt_version: str


class Answer(Record):
    """Answer a question on the displayed event version.

    `applies` takes yes, no or unsure. Every other field takes a value that the
    profile accepts for it.
    """

    version: int = Field(ge=1)
    field: ProfileField | Literal["applies"]
    value: Year | Code

    @model_validator(mode="after")
    def _value_fits_field(self) -> "Answer":
        if self.field != "applies":
            Student(**{self.field: self.value})
        elif self.value not in get_args(Confirmation):
            raise ValueError("applies takes yes, no or unsure")
        return self


class ChecklistAnswers(Record):
    """Submit the student's answers to the displayed checklist, replacing earlier ones.

    `checklist` is the ID of that checklist. An item without an answer stays open,
    unless its profile rule answers it.
    """

    version: int = Field(ge=1)
    checklist: EventId
    answers: dict[str, Confirmation] = Field(default={}, max_length=12)


class Edit(Record):
    """Edit the current task status or override displayed dates.

    A corrected date stays until the source changes that same date.
    Explicit null confirms the absence of a date only for a disputed field.
    """

    version: int = Field(ge=1)
    status: Status | None = None
    due: date | None = None
    start: date | None = None
    event_date: date | None = None


class Ack(Record):
    """Name the displayed event version for an acknowledgement or dismissal."""

    version: int = Field(ge=1)


class Seen(Ack):
    """Clear the status warning only on explicit acknowledgement."""

    confirm_status_review: bool = False
    verified_status: Literal["scheduled", "postponed", "cancelled"] | None = None

    @model_validator(mode="after")
    def _require_confirmation(self) -> "Seen":
        if self.verified_status is not None and not self.confirm_status_review:
            raise ValueError("A verified status requires confirm_status_review")
        return self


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
    `spans` index `text` of the earlier notice in Unicode code points. A study year in
    the audience counts from `reference_date`, the date of the earlier notice. The date
    is None when that notice had none or an older version saved the workspace. `stream`
    names the stream of the earlier notice, or is None when an older version saved a
    merged task. `source` tells mail from web notices and is None when an older version
    saved the workspace.
    """

    stream: Stream | None = None
    source: Source | None = None
    doc_id: str
    reference_date: date | None = None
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
    status_review: bool = False
    edited: list[DateField] = []
    decision: Decision


class Evidence(Fields):
    """Keep evidence offsets in Unicode code points into the full prepared text.

    `source_dates` holds the dates the school last stated, so a user correction can
    be compared with the next notice. `merged_streams` names the other streams that
    revise this task, and `notice_stream` the one that gave the current notice. It is
    None when an older version saved a merged task. `basis` lists the earlier notices
    that supply details missing from this one, and the evidence for each label is in one
    notice. `confirmation` is the student's own answer to whether the task applies, and
    stays while the audience and condition keep their text and the meaning of any study
    year. `checklist` splits the audience and condition of a web notice into questions.
    `changed_at` is the time of the last entry in the task's history.
    """

    id: str
    version: int
    source: Source
    stream: Stream
    doc_id: str
    notice_title: str | None = Field(default=None, repr=False)
    reference_date: date | None
    text: str
    spans: list[Span]
    arguments: list[Argument]
    event_text: str
    synthetic: bool
    privacy_review_required: bool
    extractor: str
    extraction_review: bool = False
    review_dates: list[DateField] = []
    status_review: bool = False
    status_verified: bool = False
    status_cue_hashes: list[str] = []
    cancellation_cue: bool = False
    postponement_cue: bool = False
    edited: list[DateField] = []
    basis: list[Basis] = []
    status_text: str | None = None
    attention: list[Alert] = []
    suggestion: Suggestion | None = None
    merged: list[str] = []
    merged_streams: list[Stream] = []
    notice_stream: Stream | None = None
    source_dates: dict[DateField, SourceDate] = {}
    date_baselines: dict[DateField, dict[str, date | None]] = {}
    confirmation: Confirmation | None = None
    checklist: Checklist | None = None
    changed_at: datetime | None = None

    @field_validator("basis", mode="before")
    @classmethod
    def _read_single_basis(cls, value: object) -> object:
        # Workspaces saved before API 1.4.0 hold one earlier notice or null.
        if value is None:
            return []
        return [value] if isinstance(value, dict) else value


class Task(Evidence):
    """Show the current assessment separately from the source evidence.

    `prediction` keeps the automatic decision when the student's answer replaced it, and
    the scorer's result when unclear mail applies to its recipient.
    """

    decision: Decision
    question: Question | None
    prediction: Decision | None = None


class Change(Record):
    """Record one ordered transition with its previous and current values.

    An `ignored` change keeps the current version and shows an older notice in
    `after` without applying it.
    """

    seq: int
    at: datetime
    event_id: str
    version: int
    kind: Literal["created", "revised", "reextracted", "edited", "reassessed", "ignored", "merged"]
    before: Summary | None
    after: Summary
    alerts: list[Alert] = []


class ListedTask(Fields):
    """Show one task in the list, without its evidence, question and history.

    `moved_from` is the date that ordered the task before a notice last moved it.
    """

    id: str
    version: int
    source: Source
    decision: Decision
    attention: list[Alert]
    suggestion: Suggestion | None
    status_review: bool = False
    extraction_review: bool = False
    notice_title: str | None = Field(default=None, repr=False)
    moved_from: date | None = None


class Board(Record):
    """Return the current profile with the dated and then the undated tasks.

    `last_change` is the sequence of the newest change, from which a client can follow
    `/v1/changes`. `changed` names the tasks that the submitted notice created or
    changed. `calendar` holds the subscription path after the user creates a link.
    `bamibert_hosts` lists who can receive the text of an import that selects BamiBERT:
    the team worker, the Hugging Face Space, or the worker with the Space as fallback.
    `bamibert_text_limit` is the longest redacted text that such an import accepts.
    """

    profile: Student
    events: list[ListedTask]
    pending_feeds: list[Source]
    bamibert_available: bool = False
    bamibert_hosts: list[BamibertHost] = []
    bamibert_text_limit: int | None = None
    last_change: int
    changed: list[str] = []
    calendar: str | None = None


class TaskDetail(Record):
    """Return one task with its evidence and history, including those of merged tasks.

    `checklist_available` tells whether the service can write a checklist for this
    version of the task. `profile_answers` holds the answers that the profile gives to the
    items of its checklist. `page_urls` maps a stream of the task to the school page that
    the server read for it. Mail and pasted text have no entry.
    """

    task: Task
    changes: list[Change]
    checklist_available: bool = False
    profile_answers: dict[str, Literal["yes", "no"]] = {}
    page_urls: dict[str, str] = {}


class CalendarName(Record):
    """Choose the start of the calendar path, such as `lich-hoc-cua-toi`.

    The service adds a hyphen and three random letters. They are too few to stop a program
    that tries every combination, so the name itself should be hard to guess.
    """

    name: str = Field(pattern=r"^[a-z0-9-]{12,40}$")


class CalendarLink(Record):
    """Return the path that calendar apps subscribe to."""

    path: str


class Snapshot(Record):
    """Persist one account workspace without raw source bytes or consent references.

    `seen` lists the known notices, oldest first. `latest` maps a stream to the raw hash
    of its last committed notice. `stream_links` maps an agent stream to the
    stream that first supplied its mail, oldest link first. `last_change` counts all changes.
    `removed_change` is the newest one that is missing from `changes`. `page_urls` maps
    the stream of a school page to its public address. Older workspaces load without
    these fields.
    """

    profile: Student
    events: list[Task]
    changes: list[Change]
    seen: list[tuple[str, Source, str, date | None]]
    aliases: dict[str, str]
    wording_aliases: dict[str, str] = {}
    page_actions: dict[str, list[tuple[str, int, int]]] = {}
    latest: dict[str, str] = {}
    stream_links: dict[str, str] = {}
    page_urls: dict[str, str] = {}
    # Unchanged tasks retain their versioned evidence. Keep the newer action offsets separately.
    confirmed_actions: dict[str, tuple[str, str, list[Span]]] = {}
    last_change: int = 0
    removed_change: int = 0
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
