"""Check how a timeline stays bounded while it remains usable.

Every notice here is invented and uses the pipe-delimited demo format.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app import timeline
from smartnotice.app.api import create_app
from smartnotice.app.contracts import Edit, Merge, Snapshot, Student, WebInput
from smartnotice.app.decisions import demo_decision
from smartnotice.app.errors import Conflict, HistoryRemoved, SessionFull, UnknownEvent
from smartnotice.app.timeline import Timeline

COURSE = "Đăng ký học phần | K24 | Hạn 18/12/2026"
TODAY = datetime.now(UTC).date()


@pytest.fixture
def tracker():
    return Timeline(demo_decision)


def add(tracker, text=COURSE, stream="course"):
    return tracker.replay(WebInput(kind="web", stream=stream, text=text))


def many(count, prefix="Việc số", rest="K24"):
    return "\n".join(f"{prefix} {n:03} | {rest}" for n in range(count))


def task_id(tracker, action="Đăng ký học phần"):
    return next(i for i, task in tracker.events.items() if task.action == action)


def reload(tracker):
    """Return the timeline that a restart loads."""
    state = tracker.snapshot().model_dump_json()
    return Timeline.restore(Snapshot.model_validate_json(state), demo_decision)


def test_a_full_timeline_refuses_new_tasks_only(tracker, monkeypatch):
    monkeypatch.setattr(timeline, "MAX_TASKS", 3)
    add(tracker, many(3), "list")
    before = tracker.snapshot()
    with pytest.raises(SessionFull):
        add(tracker)
    assert tracker.snapshot() == before
    first, second, _ = tracker.events
    tracker.edit(first, Edit(version=1, status="done"))
    add(tracker, many(3, rest="K24 | Hạn 20/12/2026"), "list")
    tracker.replace_profile(Student(cohort=2024))
    tracker.remove(second, tracker.events[second].version)
    assert add(tracker) and len(tracker.events) == 3


def test_the_evidence_of_all_tasks_is_bounded(tracker, monkeypatch):
    add(tracker)
    monkeypatch.setattr(timeline, "MAX_EVIDENCE", len(COURSE) + 10)
    with pytest.raises(SessionFull):
        add(tracker, "Nộp bài tập lớn | K24", "other")
    (event_id,) = tracker.events
    tracker.edit(event_id, Edit(version=1, status="done"))


def test_old_history_makes_room_and_never_blocks_a_change(tracker, monkeypatch):
    monkeypatch.setattr(timeline, "MAX_CHANGES", 12)
    add(tracker, many(5), "list")
    (event_id, *_) = tracker.events
    tracker.edit(event_id, Edit(version=1, status="done"))
    for cohort in (2024, 2025, 2024, 2025):
        tracker.replace_profile(Student(cohort=cohort))
    assert len(tracker.changes) == 12 and tracker.last_change == 26
    # Reassessments go first, but every task keeps its newest entry.
    kinds = [change.kind for change in tracker.changes]
    assert kinds.count("created") == 5 and kinds.count("edited") == 1
    assert {change.event_id for change in tracker.changes} == set(tracker.events)
    sequences = [change.seq for change in tracker.changes]
    assert sequences == sorted(set(sequences)) and sequences[-1] == 26


def test_a_client_learns_that_it_missed_removed_changes(tracker, monkeypatch):
    monkeypatch.setattr(timeline, "MAX_CHANGES", 2)
    add(tracker, many(2), "list")
    first, _ = tracker.events
    assert [change.seq for change in tracker.changes_after(1)] == [2]
    for version, status in enumerate(("done", "open", "done"), start=1):
        tracker.edit(first, Edit(version=version, status=status))
    for sequence in (0, tracker.removed_change - 1, tracker.last_change + 1):
        with pytest.raises(HistoryRemoved):
            tracker.changes_after(sequence)
    assert [change.seq for change in tracker.changes_after(4)] == [5]
    assert reload(tracker).changes_after(5) == []


def test_removing_a_task_leaves_no_trace_of_it(tracker):
    add(tracker)
    add(tracker, "Đăng ký học phần học kỳ 2 | K24 | Hạn 20/12/2026", "mail")
    add(tracker, "Đăng ký học phần đợt bổ sung | K24", "third")
    target, folded = task_id(tracker), task_id(tracker, "Đăng ký học phần học kỳ 2")
    tracker.merge(folded, Merge(version=1, into=target))
    third = tracker.events[task_id(tracker, "Đăng ký học phần đợt bổ sung")]
    assert third.suggestion
    with pytest.raises(Conflict):
        tracker.remove(target, 1)
    tracker.remove(target, 2)
    with pytest.raises(UnknownEvent):
        tracker.detail(target)
    state = tracker.snapshot().model_dump_json()
    assert target not in state and folded not in state and "học kỳ 2" not in state
    assert tracker.events[third.id].suggestion is None
    with pytest.raises(HistoryRemoved):
        tracker.changes_after(tracker.last_change - 1)


def test_clearing_leaves_only_the_profile_and_used_sequences(tracker):
    add(tracker)
    tracker.replace_profile(tracker.profile.model_copy(update={"cohort": 2024}))
    tracker.page_urls["course"] = "https://school.example/a"
    last = tracker.last_change
    tracker.clear()
    fresh = Timeline(tracker.predict, profile=tracker.profile, pending=tracker.pending)
    fresh.last_change = fresh.removed_change = last + 1
    assert tracker.snapshot() == fresh.snapshot() and tracker.profile.cohort == 2024


def test_a_removed_task_returns_only_with_a_changed_notice(tracker):
    add(tracker)
    tracker.remove(task_id(tracker), 1)
    tracker = reload(tracker)
    assert add(tracker) == [] and not tracker.events
    (event_id,) = add(tracker, COURSE.replace("18/", "22/"))
    assert tracker.events[event_id].version == 1
    assert tracker.changes[-1].seq == 3


@pytest.mark.parametrize(
    ("rest", "days", "kept"),
    [
        ("K24", 90, True),
        ("K24", 91, False),
        # A task with a later date stays until 90 days after that date.
        ("K24 | Bắt đầu {soon} | Hạn {later}", 120, True),
        ("K24 | Bắt đầu {soon} | Hạn {later}", 121, False),
        # An old date does not end a task that was just added.
        ("K24 | Hạn 01/01/2020", 90, True),
        ("K24 | Hạn 01/01/2020", 91, False),
    ],
)
def test_a_task_ends_after_its_last_date_or_change(tracker, rest, days, kept):
    soon, later = (f"{TODAY + timedelta(days=n):%d/%m/%Y}" for n in (5, 30))
    add(tracker, "Nộp đơn | " + rest.format(soon=soon, later=later))
    assert tracker.prune(TODAY + timedelta(days=days)) is not kept
    assert len(tracker.events) == len(tracker.changes) == kept


def test_known_notices_are_bounded_from_the_oldest(tracker, monkeypatch):
    monkeypatch.setattr(timeline, "MAX_SEEN", 2)
    for stream in ("one", "two", "three"):
        add(tracker, many(1, stream), stream)
    assert [key[0] for key in tracker.seen] == list(tracker.latest) == ["two", "three"]
    assert list(reload(tracker).seen) == list(tracker.seen)


def test_a_workspace_saved_before_the_counters_still_loads(tracker):
    add(tracker)
    old = tracker.snapshot().model_dump(mode="json")
    del old["last_change"], old["removed_change"], old["latest"], old["events"][0]["changed_at"]
    restored = Timeline.restore(Snapshot.model_validate(old), demo_decision)
    assert restored.last_change == 1
    assert restored.events[task_id(restored)].changed_at == restored.changes[0].at
    add(restored, COURSE.replace("18/", "22/"))
    assert [change.seq for change in restored.changes] == [1, 2]


def test_the_list_names_the_date_a_notice_replaced(tracker):
    add(tracker)
    assert tracker.board().events[0].moved_from is None
    add(tracker, COURSE.replace("18/", "22/"))
    assert tracker.board().events[0].moved_from == date(2026, 12, 18)


def test_the_api_lists_tasks_without_evidence_and_removes_them():
    with TestClient(create_app()) as client:
        token = client.post("/v1/demo", json={"empty": True}).json()["token"]
        client.headers["Authorization"] = "Bearer " + token
        body = {"kind": "web", "stream": "course", "text": COURSE}
        listed = client.post("/v1/notices", json=body).json()
        (event,) = listed["events"]
        assert listed["changed"] == [event["id"]] and "text" not in event
        full = expand(client, client.get("/v1/timeline"))
        assert COURSE in full["events"][0]["text"] and len(full["changes"]) == 1
        assert client.get("/v1/changes").json() == full["changes"]
        path = "/v1/events/" + event["id"]
        assert client.delete(path).status_code == 422
        assert client.delete(path + "?version=2").json()["code"] == "conflict"
        assert client.delete(path + "?version=1").json()["events"] == []
        assert client.get(path).json()["code"] == "not_found"
        gone = client.get("/v1/changes")
        assert (gone.status_code, gone.json()["code"]) == (410, "history_removed")
        assert client.post("/v1/notices", json=body).json()["changed"] == []


def test_pre_upgrade_snapshot_uses_seen_order_on_switch(tracker):
    from smartnotice.app.bamibert import _annotation
    from smartnotice.app.extraction import prepare_input

    page = "Đăng ký hội thảo | Hạn 28/12/2026 | đồng thời nộp học phí trước 20/12/2026"
    add(tracker, page)
    add(tracker, "Nộp học phí | Hạn 27/12/2026")
    saved = tracker.snapshot().model_dump_json(
        exclude={"page_actions", "confirmed_actions", "wording_aliases"}
    )
    restored = Timeline.restore(Snapshot.model_validate_json(saved), demo_decision)
    notice = prepare_input(WebInput(kind="web", stream="course", text=page), synthetic=True)

    def span(text, label):
        start = notice.text.index(text)
        return dict(text=text, start=start, end=start + len(text), label=label)

    event = dict(
        action=span("nộp học phí", "ACTION"),
        arguments=[
            dict(
                **span("20/12/2026", "TIME"),
                role="DEADLINE",
                date="2026-12-20",
                inferred_year=False,
            )
        ],
    )
    restored.commit("course", notice, _annotation(notice, {"events": [event]}), remote=True)
    assert restored.events[task_id(restored, "Nộp học phí")].due == date(2026, 12, 27)
