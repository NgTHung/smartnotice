"""Track task identity, revisions and user decisions inside one workspace."""

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from hashlib import sha256

from smartnotice.modeling.audience_cues import study_year_period
from smartnotice.modeling.lexicon import fold_text
from smartnotice.schemas import Annotation, Argument, Event, Notice, Span

from .checklist import (
    ChecklistDraft,
    ChecklistRequest,
    attach,
    build_request,
    carry_over,
    profile_answers,
    qualifies,
)
from .contracts import (
    Ack,
    Alert,
    Answer,
    Basis,
    Board,
    Change,
    ChecklistAnswers,
    DateField,
    Edit,
    Evidence,
    Fields,
    ListedTask,
    Merge,
    NoticeInput,
    Seen,
    Snapshot,
    Source,
    SourceDate,
    SourceStatus,
    Student,
    Suggestion,
    Summary,
    Task,
    TaskDetail,
)
from .decisions import MAIL_RECIPIENT, Predictor, assess, stated_on
from .errors import Conflict, HistoryRemoved, InvalidInput, SessionFull, UnknownEvent
from .extraction import CANCELLED, POSTPONED, extract_demo, prepare_input, run_extractor
from .feeds import FEEDS
from .questions import normalize_profile
from .schedule_tables import ScheduleRow, audience_key, read_schedule_rows

DATE_ROLES: dict[str, DateField] = {"DEADLINE": "due", "START": "start", "EVENT_TIME": "event_date"}
DATE_FIELDS: tuple[DateField, ...] = ("due", "start", "event_date")
DETAILS = {
    "AUDIENCE": "audience",
    "CHANNEL": "channel",
    "CONDITION": "conditions",
    "DOCUMENT": "documents",
}
ALERT_ORDER: tuple[Alert, ...] = (
    "cancelled",
    "postponed",
    "earlier",
    "edit_overridden",
    "later",
    "removed",
    "date_added",
    "resumed",
)
MATCH_RATIO = 0.75
MAX_TASKS = 500
MAX_CHANGES = 1500
MAX_SEEN = 2000
MAX_EVIDENCE = 4_000_000  # Code points of notice text kept as evidence of all tasks.
RETENTION = timedelta(days=90)  # After the last date or change of a task.


@dataclass
class _Update:
    task: Task
    kind: str
    alerts: list[Alert] = field(default_factory=list)
    store: bool = True


def _key(stream: str, notice: Notice, remote: bool) -> tuple:
    # A colon cannot occur in a submitted stream. Keep existing local replay keys valid.
    if remote:
        stream = "bamibert:" + stream
    return (stream, notice.source_type, notice.raw_sha256, notice.reference_date)


def _current_notice(task: Task, stream: str, notice: Notice) -> bool:
    return (
        (task.notice_stream or task.stream) == stream
        and task.source == notice.source_type
        and task.doc_id == notice.doc_id
        and task.reference_date == notice.reference_date
    )


def _task_id(identity: str) -> str:
    return sha256(identity.encode()).hexdigest()[:20]


def _row_audience(text: str, rows: list[ScheduleRow], action: Span) -> str | None:
    """Return the audience key of the schedule row that holds the action, if any."""
    for row in rows:
        if row.line[0] <= action.start and action.end <= row.line[1]:
            return audience_key(text, row)
    return None


def _switch_matches(
    groups: dict[str, list[Event]], spans: dict[str, Span], current: list[Task], existing: set[str]
) -> dict[str, str]:
    """Match nested action spans only when both directions are unambiguous.

    Reserve exact identities first. Coordinates are comparable only within the
    same prepared notice. Persist only one-to-one matches after a successful commit.
    """
    available = {task.id: task for task in current if task.id not in groups}
    matches = {}
    claims: Counter[str] = Counter()
    for key, group in groups.items():
        if key in existing:
            continue
        actions = [spans[event.action_span_id] for event in group]
        candidates = {
            task_id
            for task_id, task in available.items()
            if any(
                (a.start <= b.start and b.end <= a.end) or (b.start <= a.start and a.end <= b.end)
                for a in actions
                for b in task.spans
                if b.label == "ACTION"
            )
        }
        if len(candidates) == 1:
            matches[key] = next(iter(candidates))
        claims.update(candidates)
    return {key: candidate for key, candidate in matches.items() if claims[candidate] == 1}


def _summary(task: Task) -> Summary:
    return Summary.model_validate(task, from_attributes=True)


def _source_values(task: Evidence) -> tuple:
    # Offsets and local span IDs can shift when another line on the page changes.
    return (
        task.source,
        task.reference_date,
        task.event_text,
        [(span.label, span.text) for span in task.spans],
        [(arg.role, arg.normalized_date, arg.inferred) for arg in task.arguments],
    )


def _folded(texts: list[str]) -> list[str]:
    return [fold_text(text) for text in texts]


def _requirements(task: Evidence) -> list[tuple]:
    """Return what an applicability answer refers to.

    This is the audience and condition text, each with the period that fixes the
    meaning of a study year such as `năm thứ hai`.
    """
    return [
        (_folded(texts), study_year_period(texts, stated_on(task, label)))
        for label, texts in (("AUDIENCE", task.audience), ("CONDITION", task.conditions))
    ]


def _earlier_details(old: Evidence, new: Evidence) -> dict:
    """Return the details that `new` leaves out and the notices in `basis` that state them.

    A notice without any detail keeps all of them. Follow-up mail often repeats only
    what changed, so mail without an audience keeps the earlier audience, and the
    earlier condition unless it gives one. Mail that repeats the audience also keeps
    the earlier condition. A web page states its full text, so a detail missing there is
    a change. A merged task is the exception: a page that repeats the audience keeps a
    condition that another stream gave, or whose stream is unknown. A folded task counts
    the details in its own `basis` as stated. Each kept detail comes from the notice
    that supplies it to `old`.
    """
    latest = Basis(
        stream=old.notice_stream,
        source=old.source,
        doc_id=old.doc_id,
        reference_date=old.reference_date,
        text=old.text,
        spans=old.spans,
    )
    earlier = [latest, *old.basis]
    stated = {label for label, name in DETAILS.items() if getattr(new, name)}
    kept: set[str] = set()
    if not stated:
        kept = set(DETAILS)
    elif new.source == "email" and "AUDIENCE" not in stated:
        kept = {"AUDIENCE", "CONDITION"} - stated
    elif _folded(new.audience) == _folded(old.audience):
        givers = {n.stream for n in earlier if any(s.label == "CONDITION" for s in n.spans)}
        if new.source == "email" or (old.merged and new.notice_stream not in givers):
            kept = {"CONDITION"} - stated
    basis = list(new.basis)
    for notice in earlier:
        if spans := [span for span in notice.spans if span.label in kept]:
            basis.append(notice.model_copy(update={"spans": spans}))
    return {DETAILS[label]: getattr(old, DETAILS[label]) for label in kept} | {"basis": basis}


def _with_streams(task: Task) -> Task:
    """Name the stream of each notice in a task that an older version saved.

    Notices of a task that was never merged come from its own stream. A merged task
    does not show which stream gave each notice, so those stay unknown.
    """
    if task.merged or task.notice_stream:
        return task
    basis = [notice.model_copy(update={"stream": task.stream}) for notice in task.basis]
    return task.model_copy(update={"notice_stream": task.stream, "basis": basis})


def _anchor(task: Fields) -> date | None:
    """Return the date that orders a task: deadline, then event date, then start."""
    return task.due or task.event_date or task.start


def _last_day(task: Task) -> date:
    """Return the last date of a task, or the day of its last change if that is later."""
    days = [getattr(task, name) for name in DATE_FIELDS]
    return max(day for day in (*days, task.changed_at.date()) if day)


def _evidence_size(tasks: Iterable[Task]) -> int:
    return sum(len(task.text) + sum(len(b.text) for b in task.basis) for task in tasks)


def _streams(task: Evidence) -> set[str]:
    return {task.stream, *task.merged_streams}


def _stated_dates(arguments: list[Argument]) -> dict[DateField, SourceDate]:
    """Map time roles to date fields, using the earliest of repeated start or event dates."""
    found: dict[DateField, SourceDate] = {}
    for argument in arguments:
        name = DATE_ROLES.get(argument.role or "")
        if name is None:
            continue
        stated = SourceDate(date=argument.normalized_date, inferred=argument.inferred)
        if name in found:
            if name == "due":
                raise Conflict("Separate repeated DEADLINE dates before importing")
            stated = min(found[name], stated, key=lambda s: s.date or date.max)
        found[name] = stated
    return found


def _remote_dates(
    arguments: list[Argument], spans: dict[str, Span]
) -> tuple[dict[DateField, SourceDate], list[DateField]]:
    """Retain one agreed date per role and expose conflicts for manual confirmation."""
    dates = {}
    review = []
    roles_by_range: dict[tuple[int, int], set[str]] = {}
    for argument in arguments:
        if argument.role:
            span = spans[argument.span_id]
            roles_by_range.setdefault((span.start, span.end), set()).add(argument.role)
    disputed = {role for roles in roles_by_range.values() if len(roles) > 1 for role in roles}
    for role, name in DATE_ROLES.items():
        matches = [a for a in arguments if a.role == role]
        resolved = {a.normalized_date for a in matches if a.normalized_date is not None}
        if role in disputed or len(resolved) > 1:
            review.append(name)
        elif matches:
            dates[name] = SourceDate(
                date=next(iter(resolved), None),
                inferred=bool(resolved) and all(a.inferred for a in matches if a.normalized_date),
            )
    return dates, review


def _carries_dates(task: Evidence) -> bool:
    """Return whether cancellation preserves prior dates without a new reading."""
    cancelled = task.source_status == "cancelled" or task.cancellation_cue
    return cancelled and not any(stated.date for stated in task.source_dates.values())


def _states_new_date(task: Evidence) -> bool:
    """Return whether the only date follows a postponement word, as in `dời sang 27/12`."""
    if set(task.source_dates) != {"event_date"}:
        return False
    times = {a.span_id for a in task.arguments if a.role == "EVENT_TIME"}
    for span in task.spans:
        if span.span_id in times:
            line = task.text[: span.start].rpartition("\n")[2]
            if POSTPONED.search(line.rpartition("|")[2]):
                return True
    return False


def _status_context(
    notice: Notice, sentence_ids: set[str], spans: list[Span]
) -> tuple[str, list[str]]:
    """Return masked evidence and hashes of sentences with cues outside annotations."""
    chars = list(notice.text)
    for span in spans:
        chars[span.start : span.end] = " " * (span.end - span.start)
    parts = []
    cues = set()
    for sentence in notice.sentences:
        if sentence.sentence_id not in sentence_ids:
            continue
        masked = "".join(chars[sentence.start : sentence.end]).casefold()
        parts.append(masked)
        if CANCELLED.search(masked) or POSTPONED.search(masked):
            # Compare the original sentence, independent of model spans or offsets.
            cues.add(sha256(sentence.text.encode()).hexdigest())
    return " ".join(parts), sorted(cues)


def _source_status(text: str, dated: bool) -> tuple[SourceStatus, str | None]:
    """Treat postponement with a resolved date as a reschedule."""
    if match := CANCELLED.search(text):
        return "cancelled", match.group()
    if not dated and (match := POSTPONED.search(text)):
        return "postponed", match.group()
    return "scheduled", None


def _alerts(before: Fields, after: Fields) -> list[Alert]:
    """Classify a source revision for the user: earlier dates take priority."""
    alerts: list[Alert] = []
    moves = [(getattr(before, name), getattr(after, name)) for name in DATE_FIELDS]
    moves = [(old, new) for old, new in moves if old and new and old != new]
    if any(new < old for old, new in moves):
        alerts.append("earlier")
    elif moves:
        alerts.append("later")
    dropped = any(getattr(before, n) and not getattr(after, n) for n in DATE_FIELDS)
    if dropped and (
        after.source_status in {"scheduled", "unknown"}
        or before.source_status == after.source_status == "postponed"
    ):
        alerts.append("removed")
    if after.source_status != before.source_status and not (
        before.source_status == "unknown" and after.source_status == "scheduled"
    ):
        alerts.append("resumed" if after.source_status == "scheduled" else after.source_status)
    return alerts


def _attention(current: list[Alert], alerts: list[Alert]) -> list[Alert]:
    """Add new alerts to unacknowledged ones, dropping alerts the newest notice reverses."""
    if "resumed" in alerts:
        current = [a for a in current if a not in {"postponed", "cancelled"}]
    if {"postponed", "cancelled"} & set(alerts):
        current = [a for a in current if a != "resumed"]
    found = set(current) | set(alerts)
    return [alert for alert in ALERT_ORDER if alert in found]


def _match_score(a: str, b: str) -> float:
    a, b = a.casefold(), b.casefold()
    if min(len(a), len(b)) >= 8 and (a in b or b in a):
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class Timeline:
    """Own the latest task per stream/action and a bounded workspace history.

    `aliases` maps the identity of a merged event to the event that absorbed it,
    so later notices in either stream revise the same task. `latest` holds the raw
    hash of the last notice committed in each stream. `seen` keeps the keys of the
    last MAX_SEEN notices in order. Stream links let another computer send later
    revisions of the same mail thread into the stream that first supplied it.
    `page_urls` holds the address of each school page that a task came from.

    `last_change` counts all changes, so a sequence is never used twice.
    `removed_change` is the newest sequence that the history no longer holds.

    Callers serialize access and run one import at a time. Extraction happens
    between accepts and commit, outside that serialization, so a slow model
    leaves the workspace readable.
    """

    predict: Predictor
    profile: Student = field(default_factory=Student)
    events: dict[str, Task] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    seen: dict[tuple, None] = field(default_factory=dict)
    pending: list[Source] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    wording_aliases: dict[str, str] = field(default_factory=dict)
    page_actions: dict[str, list[tuple[str, int, int]]] = field(default_factory=dict)
    latest: dict[str, str] = field(default_factory=dict)
    stream_links: dict[str, str] = field(default_factory=dict)
    page_urls: dict[str, str] = field(default_factory=dict)
    confirmed_actions: dict[str, tuple[str, str, list[Span]]] = field(default_factory=dict)
    last_change: int = 0
    removed_change: int = 0

    def board(self) -> Board:
        """Sort by deadline, event date or start, then action, putting undated tasks last."""
        moved = self._moved_from()
        events = sorted(
            self.events.values(),
            key=lambda t: (_anchor(t) is None, _anchor(t) or date.max, t.action),
        )
        return Board(
            profile=self.profile,
            events=[
                ListedTask.model_validate(task, from_attributes=True).model_copy(
                    update={"moved_from": moved.get(task.id)}
                )
                for task in events
            ],
            pending_feeds=self.pending,
            last_change=self.last_change,
        )

    def _moved_from(self) -> dict[str, date]:
        """Map tasks to the ordering date that the last notice moving them replaced."""
        owners = {merged: task.id for task in self.events.values() for merged in task.merged}
        moved = {}
        for change in self.changes:
            if change.before and change.kind in ("revised", "reextracted", "merged"):
                was, now = _anchor(change.before), _anchor(change.after)
                if was and was != now:
                    moved[owners.get(change.event_id, change.event_id)] = was
        return moved

    def link_page(self, stream: str, url: str) -> list[str]:
        """Save the page address of a stream and return the IDs of the tasks that gain it.

        Pass only an address that the server read itself. A stream without a task is
        ignored, and a known address changes nothing.
        """
        linked = [task.id for task in self.events.values() if stream in _streams(task)]
        if not linked or self.page_urls.get(stream) == url:
            return []
        self.page_urls[stream] = url
        return linked

    def detail(
        self, event_id: str, listed_page: Callable[[str], str | None] | None = None
    ) -> TaskDetail:
        """Return a task with its evidence and history. Raise UnknownEvent without it.

        listed_page finds the address of a stream without a saved one, because an older
        version did not save it.
        """
        if event_id not in self.events:
            raise UnknownEvent("Unknown event")
        task = self.events[event_id]
        urls = {
            stream: self.page_urls.get(stream) or (listed_page(stream) if listed_page else None)
            for stream in sorted(_streams(task))
        }
        ids = {event_id, *task.merged}
        return TaskDetail(
            task=task,
            changes=[c for c in self.changes if c.event_id in ids],
            profile_answers=profile_answers(task.checklist, self.profile) if task.checklist else {},
            page_urls={stream: url for stream, url in urls.items() if url},
        )

    def changes_after(self, sequence: int) -> list[Change]:
        """Return the changes after a sequence, or raise HistoryRemoved if some are missing."""
        if not self.removed_change <= sequence <= self.last_change:
            raise HistoryRemoved
        return [change for change in self.changes if change.seq > sequence]

    def snapshot(self) -> Snapshot:
        """Return the persisted form of this workspace."""
        return Snapshot(
            profile=self.profile,
            events=list(self.events.values()),
            changes=self.changes,
            seen=list(self.seen),
            aliases=self.aliases,
            wording_aliases=self.wording_aliases,
            page_actions=self.page_actions,
            latest=self.latest,
            stream_links=self.stream_links,
            page_urls=self.page_urls,
            confirmed_actions=self.confirmed_actions,
            last_change=self.last_change,
            removed_change=self.removed_change,
            pending=self.pending,
        )

    @classmethod
    def restore(cls, snapshot: Snapshot, predict: Predictor) -> "Timeline":
        """Rebuild a workspace from `snapshot` without rescoring stored decisions.

        Unclear mail is the exception. An earlier version asked about it, but it applies,
        and `prediction` keeps the scorer's result. Every reader of a stored snapshot must
        use this method, so that all of them show the same decisions.
        """
        # Earlier snapshots mixed inferred wording with explicit merges.
        merged = {key for task in snapshot.events for key in task.merged}
        aliases = {k: v for k, v in snapshot.aliases.items() if k in merged}
        wording = {k: v for k, v in snapshot.aliases.items() if k not in merged}
        times = {change.event_id: change.at for change in snapshot.changes}
        events = {}
        for task in map(_with_streams, snapshot.events):
            if task.changed_at is None:  # An older version saved it.
                changed_at = times.get(task.id) or datetime.now(UTC)
                task = task.model_copy(update={"changed_at": changed_at})
            if task.source == "email" and task.decision.label == "UNCLEAR":
                scored = (
                    task.decision if task.decision.provider != MAIL_RECIPIENT.provider else None
                )
                update = {"decision": MAIL_RECIPIENT, "question": None, "prediction": scored}
                task = task.model_copy(update=update)
            events[task.id] = task
        pages = dict(snapshot.page_actions)
        if not pages:
            # The previous format stored the raw digest and insertion order in seen.
            for stream, _, digest, reference in snapshot.seen:
                owner = stream.removeprefix("bamibert:")
                pages[f"{owner}:{digest[:20]}:{reference}"] = []
        return cls(
            predict,
            profile=snapshot.profile,
            events=events,
            changes=list(snapshot.changes),
            last_change=max([snapshot.last_change, *(c.seq for c in snapshot.changes)]),
            removed_change=snapshot.removed_change,
            seen=dict.fromkeys(tuple(key) for key in snapshot.seen),
            pending=list(snapshot.pending),
            aliases=aliases,
            wording_aliases=wording | snapshot.wording_aliases,
            page_actions=pages,
            latest=dict(snapshot.latest),
            stream_links=dict(snapshot.stream_links),
            page_urls=dict(snapshot.page_urls),
            confirmed_actions=dict(snapshot.confirmed_actions),
        )

    def succeed(self, emptied: "Timeline") -> None:
        """Take the place of a workspace without tasks, keeping the profile fields it has.

        Its sequences are used up. A client that followed them must reload, because it has
        not seen the changes of this timeline.
        """
        chosen = emptied.profile.model_dump(exclude_none=True)
        if chosen:
            self.replace_profile(self.profile.model_copy(update=chosen))
        if emptied.last_change:
            self.last_change = max(self.last_change, emptied.last_change) + 1
            self.removed_change = self.last_change

    def _commit(self, updates: list[_Update], removed: tuple[str, ...] = ()) -> None:
        """Apply the updates together, or raise SessionFull if a growing timeline is full.

        Only growth is refused, so a full timeline still takes edits and answers.
        """
        now = datetime.now(UTC)
        for update in updates:
            update.task = update.task.model_copy(update={"changed_at": now})
        kept = {i: task for i, task in self.events.items() if i not in removed}
        after = kept | {u.task.id: u.task for u in updates if u.store}
        if len(after) > max(MAX_TASKS, len(self.events)):
            raise SessionFull
        size = _evidence_size(after.values())
        if size > MAX_EVIDENCE and size > _evidence_size(self.events.values()):
            raise SessionFull
        for update in updates:
            old = self.events.get(update.task.id)
            self.last_change += 1
            self.changes.append(
                Change(
                    seq=self.last_change,
                    at=now,
                    event_id=update.task.id,
                    version=update.task.version,
                    kind=update.kind if old else "created",
                    before=_summary(old) if old else None,
                    after=_summary(update.task),
                    alerts=update.alerts,
                )
            )
        self.events = after
        self._trim()

    def _trim(self) -> None:
        """Drop the oldest changes above MAX_CHANGES, reassessments first.

        A profile change can add one reassessment per task, and the profile explains
        them. The newest change of each task stays.
        """
        excess = len(self.changes) - MAX_CHANGES
        if excess <= 0:
            return
        newest = {change.event_id: change.seq for change in self.changes}
        spare = [c for c in self.changes if c.seq != newest[c.event_id]]
        spare.sort(key=lambda change: (change.kind != "reassessed", change.seq))
        self._forget({change.seq for change in spare[:excess]})

    def _forget(self, sequences: set[int]) -> None:
        if sequences:
            self.changes = [c for c in self.changes if c.seq not in sequences]
            self.removed_change = max(self.removed_change, *sequences)

    def _remove(self, ids: set[str]) -> None:
        """Delete tasks with their evidence and history, and every reference to them.

        `seen` stays, so a watcher that sends the same notice again does not restore a
        task. The new sequence makes clients that follow the changes reload.
        """
        merged = {event_id for i in ids for event_id in self.events[i].merged}
        self.events = {
            i: task.model_copy(update={"suggestion": None})
            if task.suggestion and self._resolve(task.suggestion.event_id) in ids
            else task
            for i, task in self.events.items()
            if i not in ids
        }
        held = {stream for task in self.events.values() for stream in _streams(task)}
        self.page_urls = {s: url for s, url in self.page_urls.items() if s in held}
        for key in ids | merged:
            self.confirmed_actions.pop(key, None)
        self.wording_aliases = {
            k: v for k, v in self.wording_aliases.items() if v not in ids | merged
        }
        self.page_actions = {
            # Retain only the removed range to suppress replay by another extractor.
            page: [
                ("", start, end) if owner in ids | merged else (owner, start, end)
                for owner, start, end in rows
            ]
            for page, rows in self.page_actions.items()
        }
        self.aliases = {i: into for i, into in self.aliases.items() if into not in ids}
        self.changes = [c for c in self.changes if c.event_id not in ids | merged]
        self.last_change += 1
        self.removed_change = self.last_change

    def _resolve(self, event_id: str) -> str:
        return self.aliases.get(event_id, event_id)

    def remove(self, event_id: str, version: int) -> None:
        """Delete the displayed task. A changed notice in its stream can add it again."""
        self._current(event_id, version)
        self._remove({event_id})

    def clear(self) -> None:
        """Delete every task, its history and the record of known notices.

        The profile and the pending synthetic feeds stay. Unlike after `remove`, the same
        notice adds its tasks again. The new sequence makes clients that follow the
        changes reload.
        """
        last = self.last_change + 1
        fresh = Timeline(self.predict, profile=self.profile, pending=self.pending)
        vars(self).update(vars(fresh) | {"last_change": last, "removed_change": last})

    def prune(self, today: date) -> bool:
        """Delete tasks RETENTION after their last date or change; return whether any ended."""
        ended = {i for i, task in self.events.items() if today - _last_day(task) > RETENTION}
        if ended:
            self._remove(ended)
        return bool(ended)

    def _create(self, evidence: Evidence) -> _Update:
        scores = [
            (_match_score(evidence.action, task.action), task)
            for task in self.events.values()
            if evidence.stream not in _streams(task)
        ]
        score, match = max(scores, key=lambda pair: pair[0], default=(0.0, None))
        if match and score >= MATCH_RATIO:
            suggestion = Suggestion(event_id=match.id, action=match.action)
            evidence = evidence.model_copy(update={"suggestion": suggestion})
        if not _carries_dates(evidence):
            readings = {}
            for name in DATE_FIELDS:
                if name not in evidence.review_dates:
                    stated = evidence.source_dates.get(name)
                    readings[name] = {evidence.extractor: stated.date if stated else None}
            evidence = evidence.model_copy(update={"date_baselines": readings})
        return _Update(assess(evidence, self.profile, self.predict), "created")

    def _known_dates(self, task: Task) -> list[DateField]:
        """Name the task's dated fields, or the last ones before a postponement."""
        states: list[Fields] = [task]
        for change in reversed(self.changes):
            if change.event_id == task.id:
                states += [state for state in (change.after, change.before) if state]
        found = ([n for n in DATE_FIELDS if getattr(state, n)] for state in states)
        return next((names for names in found if names), [])

    def _revise(self, old: Task, new: Evidence, *, same_page: bool = False) -> _Update | None:
        """Apply a newer source version to `old`, or return None when nothing changed.

        An older reference date than the current version produces an `ignored`
        change. A notice without audience, channel, condition or document spans
        keeps the task's values, with their evidence in `basis`. Mail that gives other
        details but no audience keeps the earlier audience and condition, and mail that
        repeats the audience keeps the condition. In a merged task, a page that repeats
        the audience removes only a condition from its own stream. A user-corrected date
        stays until the source changes that date. A cancellation without a date keeps
        the known dates, so calendars can mark the event cancelled. A new date after a
        word such as `dời` moves the event's only known date field. The student's answer
        stays while the audience and condition keep their text and the meaning of any
        study year. A checklist and its answers also need every quoted sentence to stay.
        """
        if old.reference_date and new.reference_date and new.reference_date < old.reference_date:
            stale = new.model_copy(update={"version": old.version})
            return _Update(assess(stale, self.profile, self.predict), "ignored", store=False)
        values: dict = {
            "status": old.status,
            "suggestion": old.suggestion,
            "merged": old.merged,
            "merged_streams": old.merged_streams,
        }
        switching = (
            (same_page or old.doc_id == new.doc_id)
            and old.reference_date == new.reference_date
            and old.source == new.source
            and old.extractor != new.extractor
            and not new.edited
        )
        remote = new.extractor == "bamibert-space"
        added_cues = set(new.status_cue_hashes).difference(old.status_cue_hashes)
        same_evidence = (
            not added_cues
            and old.notice_stream == new.notice_stream
            and _source_values(old) == _source_values(new)
            and old.cancellation_cue == new.cancellation_cue
            and old.postponement_cue == new.postponement_cue
        )
        if (
            remote
            and not switching
            and old.extractor == new.extractor
            and not new.edited
            and same_evidence
        ):
            # A quote outside this event can disappear. Check it against the new
            # page without repeating decisions on evidence already reviewed.
            if old.checklist is None or old.checklist.outdated:
                return None
            refreshed = old.model_copy(
                update={
                    "doc_id": new.doc_id,
                    "notice_title": new.notice_title,
                    "text": new.text,
                    "spans": new.spans,
                    "arguments": new.arguments,
                    "version": new.version,
                }
            )
            checklist = carry_over(refreshed, old.checklist, same=True)
            if not checklist.outdated:
                return None
            refreshed = refreshed.model_copy(update={"checklist": checklist})
            return _Update(assess(refreshed, self.profile, self.predict), "revised")
        # Extractors can disagree about spans and unlinked cues on the same line.
        repeated_text = (
            old.extractor != new.extractor
            and old.notice_stream == new.notice_stream
            and old.source == new.source
            and bool(old.event_text)
            and old.event_text == new.event_text
        )
        if (
            old.status_verified
            and (switching or same_evidence or repeated_text)
            and (not added_cues or old.source_status == "cancelled")
        ):
            new = new.model_copy(
                update={
                    "source_status": old.source_status,
                    "status_verified": True,
                    "status_cue_hashes": old.status_cue_hashes,
                    "status_review": False,
                    "status_text": None,
                }
            )
        if old.status_review and new.source_status in {"scheduled", "unknown"}:
            values["status_review"] = True
        if remote and new.source_status == "unknown":
            dated_after_pause = old.source_status in {"cancelled", "postponed"} and (
                bool(new.review_dates) or any(item.date for item in new.source_dates.values())
            )
            new = new.model_copy(
                update={
                    "source_status": old.source_status,
                    "status_review": new.status_review or dated_after_pause,
                    # The status can persist, but its quotation belongs to its source.
                    "status_text": old.status_text if old.doc_id == new.doc_id else None,
                }
            )
        known = self._known_dates(old)
        # On the same rescheduling notice, reuse the established role of the
        # same date without interpreting postponement words in remote prose.
        same_date = (
            switching
            and remote
            and set(new.source_dates) == {"event_date"}
            and len(known) == 1
            and known[0] in old.source_dates
            and new.event_date is not None
            and new.event_date == old.source_dates[known[0]].date
        )
        if (
            (same_date or (not remote and _states_new_date(new)))
            and len(known) == 1
            and known[0] != "event_date"
        ):
            (name,) = known
            new = new.model_copy(
                update={
                    "event_date": None,
                    name: new.event_date,
                    "source_dates": {name: new.source_dates["event_date"]},
                    "edited": [name] if "event_date" in new.edited else [],
                }
            )
        # Silence about a previously disputed field does not resolve it.
        pending = set(new.review_dates)
        for name in old.review_dates:
            stated = new.source_dates.get(name)
            if name not in new.edited and (stated is None or stated.date is None):
                pending.add(name)
        new = new.model_copy(
            update={
                "review_dates": [name for name in DATE_FIELDS if name in pending],
                "extraction_review": bool(pending),
            }
        )
        values |= _earlier_details(old, new)
        before, after = old.source_dates, dict(new.source_dates)
        for name in new.review_dates:
            if name in new.edited or getattr(old, name) is None:
                continue
            if name in before:
                after[name] = before[name]
            values[name] = getattr(old, name)
        alerts: list[Alert] = []
        # A merged follow-up can carry the user's own correction, which wins.
        edited = set(new.edited)
        carried = _carries_dates(new)
        if carried:
            after = dict(before)
            values |= {n: getattr(old, n) for n in DATE_FIELDS if n not in edited}
        baselines = dict(old.date_baselines)
        for name in DATE_FIELDS:
            if name in edited:
                baselines[name] = new.date_baselines.get(name, {})
                continue
            if carried:
                if name in old.edited:
                    edited.add(name)
                continue
            was, now = before.get(name), new.source_dates.get(name)
            previous = was.date if was else None
            reading = now.date if now else None
            readings = dict(old.date_baselines.get(name, {}))
            if not old.date_baselines:
                # Snapshots from before per-extractor readings were recorded.
                readings.setdefault(old.extractor, previous)
            prior = readings.get(new.extractor, previous)
            disputed = name in new.review_dates
            if not disputed:
                if not switching and prior != reading:
                    # A revised date invalidates other readings of the previous page.
                    readings.clear()
                readings[new.extractor] = reading
            baselines[name] = readings
            if name not in old.edited:
                continue
            if switching or disputed or prior == reading:
                if was is None:
                    after.pop(name, None)
                else:
                    after[name] = was
                values[name] = getattr(old, name)
                edited.add(name)
            elif getattr(new, name) != getattr(old, name):
                alerts.append("edit_overridden")
        values["date_baselines"] = baselines
        values["source_dates"] = after
        values["edited"] = [name for name in DATE_FIELDS if name in edited]
        values["inferred"] = any(s.inferred for n, s in after.items() if n not in edited)
        candidate = new.model_copy(update=values)
        same = _requirements(candidate) == _requirements(old)
        checklist = carry_over(candidate, old.checklist, same=same)
        candidate = candidate.model_copy(
            update={"confirmation": old.confirmation if same else None, "checklist": checklist}
        )
        if switching and any(
            not getattr(old, name) and getattr(candidate, name) for name in DATE_FIELDS
        ):
            alerts.append("date_added")
        unchanged = (
            _source_values(candidate) == _source_values(old)
            and candidate.source_status == old.source_status
            and candidate.status_review == old.status_review
            and candidate.status_cue_hashes == old.status_cue_hashes
            and candidate.review_dates == old.review_dates
            and candidate.status_text == old.status_text
        )
        # A quoted sentence can disappear without changing any value above.
        expired = checklist is not None and checklist.outdated and not old.checklist.outdated
        if (
            not switching
            and unchanged
            and candidate.basis == old.basis
            and not new.edited
            and not expired
        ):
            return None
        alerts = _attention([], _alerts(old, candidate) + alerts)
        stale_alert = "removed" if _anchor(candidate) else "date_added"
        current = [a for a in old.attention if a != stale_alert]
        candidate = candidate.model_copy(update={"attention": _attention(current, alerts)})
        kind = "reextracted" if switching else "revised"
        return _Update(assess(candidate, self.profile, self.predict), kind, alerts)

    def _current_actions(self, stream: str, notice: Notice) -> dict[str, Task]:
        """Locate actions on the latest page without rewriting a task's history."""
        current = {}
        for task in self.events.values():
            confirmed = self.confirmed_actions.get(task.id)
            if confirmed:
                owner, doc_id, actions = confirmed
                task = task.model_copy(
                    update={"notice_stream": owner, "doc_id": doc_id, "spans": actions}
                )
            if _current_notice(task, stream, notice):
                current[task.id] = task
        return current

    def _returning_actions(self, positions: set[tuple[str, int, int]], text: str) -> list[Task]:
        """Place tasks at the actions they had when the page last showed this version."""
        actions: dict[str, list[Span]] = {}
        for owner, start, end in sorted(positions):
            owner = self.aliases.get(owner, owner)
            if owner in self.events:
                span = Span(span_id="", label="ACTION", start=start, end=end, text=text[start:end])
                actions.setdefault(owner, []).append(span)
        return [
            self.events[owner].model_copy(update={"spans": spans})
            for owner, spans in actions.items()
        ]

    def _event_ids(self, stream: str, notice: Notice, annotation: Annotation) -> list[str]:
        """Return the task ID of each event, before aliases apply.

        The stream and the action name a task. When schedule rows repeat an action for
        different audiences, the audience joins the identity. A task that already has
        the plain identity keeps it: for the row with its audience, or for the first row
        when it was saved without one and no other event on the page uses it.
        """
        spans = {span.span_id: span for span in annotation.spans}
        actions = [spans[event.action_span_id] for event in annotation.events]
        names = [f"{stream}|{action.text.casefold()}" for action in actions]
        rows = read_schedule_rows(notice.text)
        audiences = [_row_audience(notice.text, rows, action) for action in actions]
        stated: dict[str, set[str]] = {}
        for name, audience in zip(names, audiences, strict=True):
            stated.setdefault(name, set()).add(audience or "")
        known = self.events.keys() | self.aliases.keys() | self.wording_aliases.keys()
        owners: dict[str, str] = {}
        for name, held in stated.items():
            plain = _task_id(name)
            task = self.events.get(self._resolve(self.wording_aliases.get(plain, plain)))
            if task and "" not in held:
                owned = [span for span in task.spans if span.label == "ACTION"]
                saved_rows = read_schedule_rows(task.text)
                found = {_row_audience(task.text, saved_rows, span) for span in owned}
                owners[name] = (found.pop() if len(found) == 1 else None) or ""
        ids = []
        for name, audience in zip(names, audiences, strict=True):
            plain = _task_id(name)
            separate = _task_id(f"{name}|{audience}")
            if not audience:
                ids.append(plain)
            elif separate in known:
                ids.append(separate)
            elif owners.get(name) == audience or (name not in owners and len(stated[name]) == 1):
                ids.append(plain)
            elif owners.get(name) == "":
                owners[name] = audience
                ids.append(plain)
            else:
                ids.append(separate)
        return ids

    def refresh_title(self, stream: str, notice: Notice) -> list[str]:
        """Refresh display metadata on matching tasks without re-extracting the body."""
        title = getattr(notice, "notice_title", None)
        updates = []
        for task in self.events.values():
            if _current_notice(task, stream, notice) and task.notice_title != title:
                revised = task.model_copy(
                    update={"notice_title": title, "version": task.version + 1}
                )
                updates.append(_Update(revised, "revised"))
        if updates:
            self._commit(updates)
        return [update.task.id for update in updates]

    def accepts(
        self,
        stream: str,
        notice: Notice,
        *,
        remote: bool = False,
        current: bool = False,
        preserve_extractor: bool = False,
    ) -> bool:
        """Return False for a replay. Raise if this session cannot take the notice.

        Any notice committed earlier in the stream is a replay. With current, the
        notice is known to state what the source says now, so only the latest one is,
        and a source that returns to an earlier version revises its tasks again.
        """
        if not notice.synthetic and stream.startswith("demo-"):
            raise Conflict("Reserved demo stream")
        if preserve_extractor and _key(stream, notice, not remote) in self.seen:
            return False
        known = _key(stream, notice, remote) in self.seen
        return not known or (current and self.latest.get(stream) != notice.raw_sha256)

    def mail_stream(self, stream: str, notice: Notice) -> tuple[str | None, bool]:
        """Return the stream for agent mail, or None if the notice is a replay.

        The second result says whether a replay linked a new stream. The caller
        saves the link even when extraction is skipped.
        """
        target = self.stream_links.get(stream, stream)
        if not self.accepts(target, notice, remote=True):
            return None, False

        identity = (notice.source_type, notice.raw_sha256, notice.reference_date)
        for known in self.seen:
            other = known[0].removeprefix("bamibert:")
            if known[1:] != identity or other == target:
                continue
            if target != stream or self._owns_stream(stream):
                return None, False
            self.stream_links[stream] = other
            if len(self.stream_links) > MAX_SEEN:
                del self.stream_links[next(iter(self.stream_links))]
            return None, True
        return target, False

    def _owns_stream(self, stream: str) -> bool:
        return (
            stream in self.latest
            or stream in self.stream_links.values()
            or any(page.startswith(stream + ":") for page in self.page_actions)
            or any(stream in _streams(task) for task in self.events.values())
        )

    def _remember(self, stream: str, notice: Notice, remote: bool) -> None:
        self.seen.pop(_key(stream, notice, not remote), None)
        key = _key(stream, notice, remote)
        self.seen.pop(key, None)
        self.seen[key] = None
        self.latest[stream] = notice.raw_sha256
        while len(self.seen) > MAX_SEEN:
            oldest = next(iter(self.seen))
            del self.seen[oldest]
            owner = oldest[0].removeprefix("bamibert:")
            if self.latest.get(owner) == oldest[2]:
                del self.latest[owner]

    def commit(
        self,
        stream: str,
        notice: Notice,
        annotation: Annotation,
        *,
        remote: bool = False,
        current: bool = False,
    ) -> list[str]:
        """Publish validated events from an accepted notice, or change nothing.

        Return the IDs of the tasks that got a history entry. With current, a page
        that differs from the stream's latest version revises its tasks. If the page
        showed this version before, a nested action span also finds its task when the
        match is unambiguous.

        Match exact case-folded actions within an explicit stream, following merge
        aliases. Schedule rows that state one action for different audiences are
        separate tasks. An omitted action never means cancellation; cancellation comes from
        words such as `hủy` in the notice. Commits apply in call order, except that a
        notice with an older reference date never replaces a newer one.
        """
        spans = {s.span_id: s for s in annotation.spans}
        sentences = {s.sentence_id: s.text for s in notice.sentences}
        groups: dict[str, list[Event]] = {}
        updates: list[_Update] = []
        raw_groups: dict[str, list[Event]] = {}
        for event, event_id in zip(
            annotation.events, self._event_ids(stream, notice, annotation), strict=True
        ):
            raw_groups.setdefault(event_id, []).append(event)
        # Separate mentions disprove an inferred match, never a user's merge.
        wording = dict(self.wording_aliases)
        owners = [wording.get(key, key) for key in raw_groups]
        counts = Counter(owners)
        for key, group in raw_groups.items():
            if counts[wording.get(key, key)] > 1:
                wording.pop(key, None)
            owner = wording.get(key, key)
            groups.setdefault(self.aliases.get(owner, owner), []).extend(group)
        switching = _key(stream, notice, not remote) in self.seen and (
            not current or self.latest.get(stream) == notice.raw_sha256
        )
        matches = {}
        confirmed = dict(self.confirmed_actions)
        current_actions = {}
        page = f"{stream}:{notice.doc_id}:{notice.reference_date}"
        positions = set(self.page_actions.get(page, []))
        # Switching never refreshes a page's place in first-import order.
        order = {key: i for i, key in enumerate(self.page_actions)} if switching else {}
        supplied = {self.aliases.get(owner, owner) for owner, _, _ in positions}
        if switching:
            current_actions = self._current_actions(stream, notice)
            if not positions:
                # Older snapshots have version history but no action offsets.
                supplied.update(
                    self.aliases.get(c.event_id, c.event_id)
                    for c in self.changes
                    if c.kind != "ignored"
                    and c.after.doc_id == notice.doc_id
                    and c.after.reference_date == notice.reference_date
                )
            # Compare offsets only on this exact page. A nested phrase can name
            # an action that has since moved to a different revision.
            removed = {
                notice.text[start:end].casefold() for owner, start, end in positions if not owner
            }
            stale = [
                (start, end)
                for owner, start, end in positions
                if owner and self.aliases.get(owner, owner) not in current_actions
            ]
            for key, group in list(groups.items()):
                if key in current_actions:
                    continue
                actions = [spans[e.action_span_id] for e in group]
                if any(a.text.casefold() in removed for a in actions) or any(
                    (start <= a.start and a.end <= end) or (a.start <= start and end <= a.end)
                    for a in actions
                    for start, end in stale
                ):
                    del groups[key]
            matches = _switch_matches(
                groups, spans, list(current_actions.values()), set(self.events)
            )
        elif current and positions:
            # The page returned to this version, and another span can name its action.
            matches = _switch_matches(
                groups, spans, self._returning_actions(positions, notice.text), set(self.events)
            )
        linked_sentences = {
            sid for event in annotation.events for sid in event.evidence_sentence_ids
        }
        unlinked = set(sentences) - linked_sentences if remote else set()
        for key, group in groups.items():
            event_id = matches.get(key, key)
            # A multi-action document may still be current for only some tasks.
            old = self.events.get(event_id)
            if switching and event_id not in current_actions:
                if event_id in supplied:
                    continue
                if old and (
                    not old.reference_date
                    or not notice.reference_date
                    or old.reference_date == notice.reference_date
                ):
                    owner = old.notice_stream or old.stream
                    doc_id = old.doc_id
                    if event_id in confirmed:
                        owner, doc_id, _ = confirmed[event_id]
                    previous = f"{owner}:{doc_id}:{old.reference_date}"
                    if order.get(page, -1) < order.get(previous, -1):
                        continue
            if len(group) > 1 and not remote:
                raise Conflict("Ambiguous action. Split the notices into separate streams.")
            actions = [spans[e.action_span_id] for e in group]
            positions.update((event_id, a.start, a.end) for a in actions)
            action = actions[0]
            arguments = [arg for e in group for arg in e.arguments]
            sentence_ids = {sid for e in group for sid in e.evidence_sentence_ids}
            event_text = "\n".join(sentences[s] for s in sentences if s in sentence_ids)
            context, cue_hashes = _status_context(notice, sentence_ids | unlinked, annotation.spans)
            review_dates = []
            status_review = False
            if remote:
                dates, review_dates = _remote_dates(arguments, spans)
                status_review = bool(CANCELLED.search(context) or POSTPONED.search(context))
                status, status_text = "unknown", None
            else:
                dates = _stated_dates(arguments)
                status, status_text = _source_status(
                    context,
                    any(stated.date for stated in dates.values()),
                )
            linked = list(
                {s.span_id: s for s in actions + [spans[a.span_id] for a in arguments]}.values()
            )
            evidence = Evidence(
                id=event_id,
                version=old.version + 1 if old else 1,
                action=old.action if old else action.text,
                stream=old.stream if old else stream,
                notice_stream=stream,
                source=notice.source_type,
                doc_id=notice.doc_id,
                notice_title=getattr(notice, "notice_title", None),
                reference_date=notice.reference_date,
                text=notice.text,
                event_text=event_text,
                spans=linked,
                arguments=arguments,
                extraction_review=bool(review_dates),
                review_dates=review_dates,
                status_review=status_review,
                status_cue_hashes=cue_hashes if remote else [],
                cancellation_cue=remote and bool(CANCELLED.search(context)),
                postponement_cue=remote and bool(POSTPONED.search(context)),
                audience=[s.text for s in linked if s.label == "AUDIENCE"],
                channel=[s.text for s in linked if s.label == "CHANNEL"],
                conditions=[s.text for s in linked if s.label == "CONDITION"],
                documents=[s.text for s in linked if s.label == "DOCUMENT"],
                **{name: stated.date for name, stated in dates.items()},
                source_dates=dates,
                inferred=any(stated.inferred for stated in dates.values()),
                source_status=status,
                status_text=status_text,
                synthetic=notice.synthetic,
                privacy_review_required=notice.privacy_review_required,
                extractor=annotation.annotator_id,
            )
            update = (
                self._revise(
                    old,
                    evidence,
                    same_page=event_id in current_actions,
                )
                if old
                else self._create(evidence)
            )
            if update:
                updates.append(update)
                if update.store:
                    confirmed.pop(event_id, None)
            else:
                confirmed[event_id] = (stream, notice.doc_id, actions)
        self._commit(updates)
        self.page_actions[page] = sorted(positions)
        while len(self.page_actions) > MAX_SEEN:
            del self.page_actions[next(iter(self.page_actions))]
        self.confirmed_actions = confirmed
        self.wording_aliases = wording | matches
        self._remember(stream, notice, remote)
        return [update.task.id for update in updates]

    def replay(self, data: NoticeInput) -> list[str]:
        """Import one synthetic snapshot with the local demo extractor, as `commit` does."""
        notice = prepare_input(data, synthetic=True)
        if not self.accepts(data.stream, notice):
            return []
        return self.commit(data.stream, notice, run_extractor(extract_demo, notice))

    def poll(self, source: Source) -> list[str]:
        """Advance a pending synthetic feed by one snapshot, preserving it on failure."""
        if source not in self.pending:
            return []
        feed = FEEDS[source]
        changed = self.replay(feed[len(feed) - self.pending.count(source)])
        self.pending.remove(source)
        return changed

    def _current(self, event_id: str, version: int) -> Task:
        if event_id not in self.events:
            raise UnknownEvent("Unknown event")
        task = self.events[event_id]
        if task.version != version:
            raise Conflict("The task changed. Refresh before retrying.")
        return task

    def edit(self, event_id: str, edit: Edit) -> None:
        """Record a user action without modifying the prepared source spans."""
        task = self._current(event_id, edit.version)
        changes = edit.model_dump(exclude_none=True, exclude={"version"})
        for name in edit.model_fields_set.intersection(DATE_FIELDS):
            if getattr(edit, name) is None:
                if name not in task.review_dates:
                    raise InvalidInput("Only a disputed date can be confirmed absent")
                changes[name] = None
        if not changes:
            raise InvalidInput("Change the status or a date")
        if task.extraction_review and any(name in changes for name in DATE_FIELDS):
            pending = [name for name in task.review_dates if name not in changes]
            changes.update(review_dates=pending, extraction_review=bool(pending))
        corrected = set(task.edited) | {name for name in DATE_FIELDS if name in changes}
        if corrected != set(task.edited):
            edited = [name for name in DATE_FIELDS if name in corrected]
            inferred = any(s.inferred for n, s in task.source_dates.items() if n not in edited)
            changes.update(edited=edited, inferred=inferred)
        self._commit(
            [_Update(task.model_copy(update=changes | {"version": task.version + 1}), "edited")]
        )

    def acknowledge(self, event_id: str, ack: Seen) -> None:
        """Version a status confirmation because it can change calendar status."""
        task = self._current(event_id, ack.version)
        if ack.verified_status is not None and not task.status_review:
            raise Conflict("No status review is pending")
        if task.status_review and ack.confirm_status_review:
            status = ack.verified_status or task.source_status
            if (
                not ack.verified_status
                and status == "scheduled"
                and (task.cancellation_cue or task.postponement_cue)
            ):
                status = "unknown"
            confirmed = task.model_copy(
                update={
                    "attention": [],
                    "status_review": False,
                    "version": task.version + 1,
                    "source_status": status,
                    "status_verified": ack.verified_status is not None,
                    "status_text": task.status_text if status == task.source_status else None,
                }
            )
            self._commit([_Update(confirmed, "edited")])
        else:
            self.events[event_id] = task.model_copy(update={"attention": []})

    def separate(self, event_id: str, ack: Ack) -> None:
        """Dismiss a pending merge suggestion and keep both events."""
        task = self._current(event_id, ack.version)
        if task.suggestion is None:
            raise Conflict("No merge suggestion is pending")
        self.events[event_id] = task.model_copy(update={"suggestion": None})

    def merge(self, event_id: str, merge: Merge) -> None:
        """Fold the displayed event into `merge.into` as a source revision of that event.

        The target keeps its identity, action name and user status. The folded
        event's history stays under its own ID, listed in the target's `merged`.
        Details that the folded event kept from its own earlier notices count as its
        values, and their evidence stays in `basis`. The target keeps its condition when
        the folded event has the same audience and no condition. An older folded notice
        leaves the target's source values unchanged. The student's answer to the folded
        event and its checklist are dropped. Events that share a stream stay separate,
        because one page or thread can list both.
        """
        source = self._current(event_id, merge.version)
        target_id = self._resolve(merge.into)
        if target_id == event_id:
            raise Conflict("Choose a different event to merge into")
        if target_id not in self.events:
            raise UnknownEvent("Unknown event")
        target = self.events[target_id]
        if _streams(source) & _streams(target):
            raise Conflict("Notices in one stream describe separate events")
        target = target.model_copy(
            update={
                "merged": target.merged + [event_id] + source.merged,
                "merged_streams": target.merged_streams + [source.stream] + source.merged_streams,
            }
        )
        evidence = Evidence(
            **source.model_dump(include=set(Evidence.model_fields))
            | {
                "id": target.id,
                "version": target.version + 1,
                "action": target.action,
                "stream": target.stream,
                "attention": [],
                "suggestion": None,
                "confirmation": None,
                "checklist": None,
                "merged": [],
                "merged_streams": [],
            }
        )
        update = self._revise(target, evidence)
        replaced = update is not None and update.store
        if not replaced:
            update = _Update(target, "merged")
            update.task = target.model_copy(update={"version": target.version + 1})
        update.kind = "merged"
        self._commit([update], removed=(event_id,))
        self.confirmed_actions.pop(event_id, None)
        if replaced:
            self.confirmed_actions.pop(target.id, None)
        for alias, owner in self.aliases.items():
            if owner == event_id:
                self.aliases[alias] = target.id
        self.aliases |= dict.fromkeys([event_id] + source.merged, target.id)

    def answer(self, event_id: str, answer: Answer) -> None:
        """Store a profile value, or the student's own decision about one task.

        A profile value needs a matching pending question. `applies` needs an
        unclear task, mail that applies only because it reached the student, an earlier
        answer to change or a decision by the checklist. Raise Conflict otherwise.
        """
        task = self._current(event_id, answer.version)
        if answer.field != "applies":
            if not task.question or task.question.field != answer.field:
                raise Conflict("No matching question is pending")
            self.replace_profile(self.profile.model_copy(update={answer.field: answer.value}))
            return
        if task.confirmation is None and task.decision.provider != MAIL_RECIPIENT.provider:
            self._require_open(task)
        if task.confirmation == answer.value:
            return
        answered = task.model_copy(
            update={"confirmation": answer.value, "version": task.version + 1}
        )
        self._commit([_Update(assess(answered, self.profile, self.predict), "reassessed")])

    @staticmethod
    def _require_open(task: Task) -> None:
        """Raise Conflict when something other than the student decided the task."""
        decision = task.decision
        if decision.label != "UNCLEAR" and decision.provider not in (
            "student",
            "student-checklist",
        ):
            raise Conflict("This task already has a decision")

    def wants_checklist(self, event_id: str) -> bool:
        """Return whether a checklist can help and none is current. Raise UnknownEvent."""
        if event_id not in self.events:
            raise UnknownEvent("Unknown event")
        task = self.events[event_id]
        return qualifies(task) and (task.checklist is None or task.checklist.outdated)

    def checklist_request(self, event_id: str, version: int) -> ChecklistRequest | None:
        """Return what the provider needs, or None when the task has a current checklist.

        Raise Conflict for a changed task, or for one that a checklist cannot help.
        """
        task = self._current(event_id, version)
        if task.checklist and not task.checklist.outdated:
            return None
        if not qualifies(task):
            raise Conflict("This task cannot have a checklist")
        return build_request(task)

    def store_checklist(
        self,
        event_id: str,
        version: int,
        request: ChecklistRequest,
        draft: ChecklistDraft,
        model: str,
    ) -> None:
        """Attach the draft that was written for `request`, without a new version.

        Raise Conflict when the task changed or was decided in the meantime. A removed
        task that a corrected notice added again has the same ID and version, so the
        request must match too. A checklist that is already current stays.
        """
        current = self.checklist_request(event_id, version)
        if current is None:
            return
        if current != request:
            raise Conflict("The task changed. Refresh before retrying.")
        task = self.events[event_id]
        update = {"checklist": attach(task, draft, model)}
        self.events[event_id] = task.model_copy(update=update)

    def submit_checklist(self, event_id: str, submission: ChecklistAnswers) -> None:
        """Decide the task from the student's answers, which replace an earlier yes or no.

        Raise Conflict for a changed task, another or outdated checklist, or a task that
        the model decided. Raise InvalidInput for an unknown item.
        """
        task = self._current(event_id, submission.version)
        checklist = task.checklist
        if checklist is None or checklist.outdated or checklist.id != submission.checklist:
            raise Conflict("The checklist changed. Refresh before retrying.")
        self._require_open(task)
        if not submission.answers.keys() <= {item.id for item in checklist.items}:
            raise InvalidInput("Answer only the questions of this checklist")
        submitted = checklist.model_copy(update={"answers": submission.answers, "submitted": True})
        if submitted == checklist and task.confirmation is None:
            return
        answered = task.model_copy(
            update={"checklist": submitted, "confirmation": None, "version": task.version + 1}
        )
        self._commit([_Update(assess(answered, self.profile, self.predict), "reassessed")])

    def replace_profile(self, profile: Student) -> None:
        """Rescore every task atomically and record changed decisions only.

        A new confidence, hint or question replaces the old one without a new
        version, so repeated profile edits do not fill the change history.
        """
        profile = normalize_profile(profile)
        updates, silent = [], []
        for old in self.events.values():
            new = assess(old, profile, self.predict)
            if (new.decision.label, new.decision.provider) != (
                old.decision.label,
                old.decision.provider,
            ):
                revised = new.model_copy(update={"version": old.version + 1})
                updates.append(_Update(revised, "reassessed"))
            elif new != old:
                silent.append(new)
        self._commit(updates)
        self.events |= {task.id: task for task in silent}
        self.profile = profile
