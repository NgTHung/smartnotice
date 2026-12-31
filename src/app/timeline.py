"""Track task identity, revisions and user decisions inside one workspace."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from hashlib import sha256

from smartnotice.modeling.audience_cues import study_year_period
from smartnotice.modeling.lexicon import fold_text
from smartnotice.schemas import Annotation, Argument, Notice, Span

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


def _key(stream: str, notice: Notice) -> tuple:
    return (stream, notice.source_type, notice.raw_sha256, notice.reference_date)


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


def _source_status(
    notice: Notice, sentence_ids: list[str], spans: list[Span], dated: bool
) -> tuple[SourceStatus, str | None]:
    """Read cancellation or postponement words in the event's evidence sentences.

    Only text outside annotated spans counts, so an action such as `Hủy học phần`,
    an audience such as `Sinh viên hủy học phần` or a condition such as `nếu không
    sẽ bị hủy` does not cancel the event. Postponement words count only when the
    event has no resolved date; a notice such as `hoãn sang 27/12` is a reschedule.
    """
    chars = list(notice.text)
    for span in spans:
        chars[span.start : span.end] = " " * (span.end - span.start)
    text = " ".join(
        "".join(chars[s.start : s.end]) for s in notice.sentences if s.sentence_id in sentence_ids
    ).casefold()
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
    if dropped and after.source_status == "scheduled":
        alerts.append("removed")
    if after.source_status != before.source_status:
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
    last MAX_SEEN notices in order.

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
    latest: dict[str, str] = field(default_factory=dict)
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
            if change.before and change.kind in ("revised", "merged"):
                was, now = _anchor(change.before), _anchor(change.after)
                if was and was != now:
                    moved[owners.get(change.event_id, change.event_id)] = was
        return moved

    def detail(self, event_id: str) -> TaskDetail:
        """Return a task with its evidence and history. Raise UnknownEvent without it."""
        if event_id not in self.events:
            raise UnknownEvent("Unknown event")
        task = self.events[event_id]
        ids = {event_id, *task.merged}
        return TaskDetail(
            task=task,
            changes=[c for c in self.changes if c.event_id in ids],
            profile_answers=profile_answers(task.checklist, self.profile) if task.checklist else {},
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
            latest=self.latest,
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
        return cls(
            predict,
            profile=snapshot.profile,
            events=events,
            changes=list(snapshot.changes),
            last_change=max([snapshot.last_change, *(c.seq for c in snapshot.changes)]),
            removed_change=snapshot.removed_change,
            seen=dict.fromkeys(tuple(key) for key in snapshot.seen),
            pending=list(snapshot.pending),
            aliases=dict(snapshot.aliases),
            latest=dict(snapshot.latest),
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
        return _Update(assess(evidence, self.profile, self.predict), "created")

    def _known_dates(self, task: Task) -> list[DateField]:
        """Name the task's dated fields, or the last ones before a postponement."""
        states: list[Fields] = [task]
        for change in reversed(self.changes):
            if change.event_id == task.id:
                states += [state for state in (change.after, change.before) if state]
        found = ([n for n in DATE_FIELDS if getattr(state, n)] for state in states)
        return next((names for names in found if names), [])

    def _revise(self, old: Task, new: Evidence) -> _Update | None:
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
        known = self._known_dates(old)
        if _states_new_date(new) and len(known) == 1 and known[0] != "event_date":
            (name,) = known
            new = new.model_copy(
                update={
                    "event_date": None,
                    name: new.event_date,
                    "source_dates": {name: new.source_dates["event_date"]},
                    "edited": [name] if "event_date" in new.edited else [],
                }
            )
        values |= _earlier_details(old, new)
        before, after = old.source_dates, new.source_dates
        alerts: list[Alert] = []
        # A merged follow-up can carry the user's own correction, which wins.
        edited = set(new.edited)
        if new.source_status == "cancelled" and not any(s.date for s in after.values()):
            after = before
            values |= {n: getattr(old, n) for n in DATE_FIELDS if n not in edited}
        for name in set(old.edited) - edited:
            was, now = before.get(name), after.get(name)
            if (was and was.date) == (now and now.date):
                values[name] = getattr(old, name)
                edited.add(name)
            else:
                alerts.append("edit_overridden")
        values["source_dates"] = after
        values["edited"] = [name for name in DATE_FIELDS if name in edited]
        values["inferred"] = any(s.inferred for n, s in after.items() if n not in edited)
        candidate = new.model_copy(update=values)
        same = _requirements(candidate) == _requirements(old)
        checklist = carry_over(candidate, old.checklist, same=same)
        candidate = candidate.model_copy(
            update={"confirmation": old.confirmation if same else None, "checklist": checklist}
        )
        unchanged = _source_values(candidate) == _source_values(old)
        # A quoted sentence can disappear without changing any value above.
        expired = checklist is not None and checklist.outdated and not old.checklist.outdated
        if unchanged and candidate.basis == old.basis and not new.edited and not expired:
            return None
        alerts = _attention([], _alerts(old, candidate) + alerts)
        current = [a for a in old.attention if a != "removed" or _anchor(candidate) is None]
        candidate = candidate.model_copy(update={"attention": _attention(current, alerts)})
        return _Update(assess(candidate, self.profile, self.predict), "revised", alerts)

    def accepts(self, stream: str, notice: Notice, *, current: bool = False) -> bool:
        """Return False for a replay. Raise Conflict for a reserved stream.

        Any notice committed earlier in the stream is a replay. With current, the
        notice is known to state what the source says now, so only the latest one is,
        and a source that returns to an earlier version revises its tasks again.
        """
        if not notice.synthetic and stream.startswith("demo-"):
            raise Conflict("Reserved demo stream")
        known = _key(stream, notice) in self.seen
        return not known or (current and self.latest.get(stream) != notice.raw_sha256)

    def _remember(self, stream: str, notice: Notice) -> None:
        key = _key(stream, notice)
        self.seen.pop(key, None)
        self.seen[key] = None
        self.latest[stream] = notice.raw_sha256
        while len(self.seen) > MAX_SEEN:
            oldest = next(iter(self.seen))
            del self.seen[oldest]
            if self.latest.get(oldest[0]) == oldest[2]:
                del self.latest[oldest[0]]

    def commit(self, stream: str, notice: Notice, annotation: Annotation) -> list[str]:
        """Publish validated events from an accepted notice, or change nothing.

        Return the IDs of the tasks that got a history entry.

        Match exact case-folded actions within an explicit stream, following merge
        aliases. An omitted action never means cancellation; cancellation comes from
        words such as `hủy` in the notice. Commits apply in call order, except that a
        notice with an older reference date never replaces a newer one.
        """
        spans = {s.span_id: s for s in annotation.spans}
        sentences = {s.sentence_id: s.text for s in notice.sentences}
        matched: set[str] = set()
        updates: list[_Update] = []
        for event in annotation.events:
            action = spans[event.action_span_id]
            identity = stream + "|" + action.text.casefold()
            event_id = sha256(identity.encode()).hexdigest()[:20]
            event_id = self._resolve(event_id)
            if event_id in matched:
                raise Conflict("Ambiguous action. Split the notices into separate streams.")
            matched.add(event_id)
            old = self.events.get(event_id)
            dates = _stated_dates(event.arguments)
            status, status_text = _source_status(
                notice,
                event.evidence_sentence_ids,
                annotation.spans,
                any(stated.date for stated in dates.values()),
            )
            linked = [action] + [spans[a.span_id] for a in event.arguments]
            evidence = Evidence(
                id=event_id,
                version=old.version + 1 if old else 1,
                action=old.action if old else action.text,
                stream=old.stream if old else stream,
                notice_stream=stream,
                source=notice.source_type,
                doc_id=notice.doc_id,
                reference_date=notice.reference_date,
                text=notice.text,
                event_text="\n".join(sentences[s] for s in event.evidence_sentence_ids),
                spans=linked,
                arguments=event.arguments,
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
            update = self._revise(old, evidence) if old else self._create(evidence)
            if update:
                updates.append(update)
        self._commit(updates)
        self._remember(stream, notice)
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
        if not changes:
            raise InvalidInput("Change the status or a date")
        corrected = set(task.edited) | {name for name in DATE_FIELDS if name in changes}
        if corrected != set(task.edited):
            edited = [name for name in DATE_FIELDS if name in corrected]
            inferred = any(s.inferred for n, s in task.source_dates.items() if n not in edited)
            changes.update(edited=edited, inferred=inferred)
        self._commit(
            [_Update(task.model_copy(update=changes | {"version": task.version + 1}), "edited")]
        )

    def acknowledge(self, event_id: str, ack: Ack) -> None:
        """Clear unacknowledged alerts on the displayed version without a new version."""
        task = self._current(event_id, ack.version)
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
        if update is None or not update.store:
            update = _Update(target, "merged")
            update.task = target.model_copy(update={"version": target.version + 1})
        update.kind = "merged"
        self._commit([update], removed=(event_id,))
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
