"""Track task identity, revisions and user decisions inside one session."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from hashlib import sha256

from smartnotice.schemas import Annotation, Notice

from .contracts import (
    Answer,
    Board,
    Change,
    Edit,
    Evidence,
    NoticeInput,
    Source,
    Student,
    Summary,
    Task,
)
from .decisions import Predictor, assess
from .errors import Conflict, InvalidInput, SessionFull, UnknownEvent
from .extraction import extract_demo, prepare_input, run_extractor
from .feeds import FEEDS


@dataclass(frozen=True)
class Import:
    """Carry one prepared notice from its arrival to its commit."""

    stream: str
    notice: Notice
    order: int

    @property
    def key(self) -> tuple:
        """Identify a replay by stream, source kind, source bytes and reference date."""
        notice = self.notice
        return (self.stream, notice.source_type, notice.raw_sha256, notice.reference_date)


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


@dataclass
class Timeline:
    """Own the latest task per stream/action and an append-only session history.

    Callers serialize access. Run extraction between begin and commit, outside
    that serialization, so a slow model leaves the session readable.
    """

    predict: Predictor
    profile: Student = field(default_factory=Student)
    events: dict[str, Task] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    seen: set[tuple] = field(default_factory=set)
    pending: list[Source] = field(default_factory=list)
    arrivals: int = 0
    committed: dict[str, int] = field(default_factory=dict)

    def board(self) -> Board:
        """Sort by deadline, then action, putting unresolved dates last."""
        events = sorted(
            self.events.values(), key=lambda t: (t.due is None, t.due or date.max, t.action)
        )
        return Board(
            profile=self.profile, events=events, changes=self.changes, pending_feeds=self.pending
        )

    def _commit(self, tasks: list[Task], kind: str) -> None:
        if (
            len(self.changes) + len(tasks) > 300
            or len(self.events.keys() | {t.id for t in tasks}) > 60
        ):
            raise SessionFull("Session capacity reached. Start a new session.")
        for task in tasks:
            old = self.events.get(task.id)
            self.changes.append(
                Change(
                    seq=len(self.changes) + 1,
                    at=datetime.now(UTC),
                    event_id=task.id,
                    version=task.version,
                    kind=kind if old else "created",
                    before=_summary(old) if old else None,
                    after=_summary(task),
                )
            )
            self.events[task.id] = task

    def _is_new(self, item: Import) -> bool:
        if item.key in self.seen:
            return False
        if len(self.seen) >= 300:
            raise SessionFull("Snapshot limit reached. Start a new session.")
        return True

    def begin(self, stream: str, notice: Notice) -> Import | None:
        """Record the arrival order of a notice, or return None for a replay."""
        if not notice.synthetic and stream.startswith("demo-"):
            raise Conflict("Reserved demo stream")
        item = Import(stream, notice, self.arrivals + 1)
        if not self._is_new(item):
            return None
        self.arrivals += 1
        return item

    def commit(self, item: Import, annotation: Annotation) -> None:
        """Publish validated events from one import, or leave the session unchanged.

        Match exact case-folded actions within an explicit stream. An omitted
        action never means cancellation. A replay committed in the meantime is
        ignored. Raise Conflict if a later arrival in this stream came first.
        """
        if not self._is_new(item):
            return
        if self.committed.get(item.stream, 0) > item.order:
            raise Conflict("A newer snapshot of this stream was already imported")
        notice = item.notice
        spans = {s.span_id: s for s in annotation.spans}
        sentences = {s.sentence_id: s.text for s in notice.sentences}
        tasks = {}
        for event in annotation.events:
            action = spans[event.action_span_id]
            identity = item.stream + "|" + action.text.casefold()
            event_id = sha256(identity.encode()).hexdigest()[:20]
            if event_id in tasks:
                raise Conflict("Ambiguous action. Split the notices into separate streams.")
            old = self.events.get(event_id)
            deadlines = [a for a in event.arguments if a.role == "DEADLINE"]
            if len(deadlines) > 1:
                raise Conflict("Separate multiple deadlines before importing")
            deadline = deadlines[0] if deadlines else None
            linked = [action] + [spans[a.span_id] for a in event.arguments]
            evidence = Evidence(
                id=event_id,
                version=old.version + 1 if old else 1,
                action=action.text,
                stream=item.stream,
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
                due=deadline.normalized_date if deadline else None,
                inferred=deadline.inferred if deadline else False,
                status=old.status if old else "open",
                synthetic=notice.synthetic,
                privacy_review_required=notice.privacy_review_required,
                extractor=annotation.annotator_id,
            )
            tasks[event_id] = assess(evidence, self.profile, self.predict)
        changed = [
            task
            for task in tasks.values()
            if task.id not in self.events
            or _source_values(task) != _source_values(self.events[task.id])
        ]
        self._commit(changed, "revised")
        self.seen.add(item.key)
        self.committed[item.stream] = item.order

    def replay(self, data: NoticeInput) -> None:
        """Import one synthetic snapshot with the local demo extractor."""
        item = self.begin(data.stream, prepare_input(data, synthetic=True))
        if item:
            self.commit(item, run_extractor(extract_demo, item.notice))

    def poll(self, source: Source) -> None:
        """Advance a pending synthetic feed once, preserving it on failure."""
        if source in self.pending:
            self.replay(FEEDS[source][1])
            self.pending.remove(source)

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
            raise InvalidInput("Change the status or the deadline")
        if "due" in changes:
            changes.update(inferred=False, due_edited=True)
        self._commit([task.model_copy(update=changes | {"version": task.version + 1})], "edited")

    def answer(self, event_id: str, answer: Answer) -> None:
        """Reject stale questions before replacing the missing profile value."""
        task = self._current(event_id, answer.version)
        if not task.question or task.question.field != answer.field:
            raise Conflict("No matching question is pending")
        self.replace_profile(self.profile.model_copy(update={answer.field: answer.value}))

    def replace_profile(self, profile: Student) -> None:
        """Rescore every task atomically and record changed assessments only."""
        tasks = []
        for old in self.events.values():
            new = assess(old, profile, self.predict)
            if new != old:
                tasks.append(new.model_copy(update={"version": old.version + 1}))
        self._commit(tasks, "reassessed")
        self.profile = profile
