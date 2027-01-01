"""Check how the timeline stores, keeps and drops requirement checklists.

Every notice here is invented and uses the pipe-delimited demo format.
"""

import base64
import json
from datetime import date

import pytest
from smartnotice.app.checklist import parse_draft
from smartnotice.app.contracts import (
    Answer,
    ChecklistAnswers,
    Edit,
    MailInput,
    Merge,
    Snapshot,
    Student,
    WebInput,
)
from smartnotice.app.decisions import LightGBMAdapter
from smartnotice.app.errors import Conflict, InvalidInput, UnknownEvent
from smartnotice.app.extraction import extract_demo, prepare_input
from smartnotice.app.timeline import Timeline

TEXT = "Nộp đơn | Sinh viên Khoa CNTT | Hạn 18/12/2026 | Nếu đủ 90 tín chỉ"
FACULTY = {
    "id": "a",
    "quote": "Sinh viên Khoa CNTT",
    "question": "Bạn thuộc Khoa CNTT?",
    "expects": "yes",
    "profile": None,
}
CREDITS = {
    "id": "b",
    "quote": "Nếu đủ 90 tín chỉ",
    "question": "Bạn đã tích lũy đủ 90 tín chỉ?",
    "expects": "yes",
    "profile": None,
}
YES = {"a": "yes", "b": "yes"}


def model():
    return LightGBMAdapter(lambda row: (0.1, 0.1, 0.8), threshold=0.9608)


def timeline():
    return Timeline(model(), profile=Student(major="CNTT"))


@pytest.fixture
def tracker():
    """Start with a major, because a missing profile field is asked first."""
    return timeline()


def commit(tracker, data):
    notice = prepare_input(data)
    tracker.commit(data.stream, notice, extract_demo(notice))


def web(tracker, text=TEXT, stream="course", day=None):
    commit(tracker, WebInput(kind="web", stream=stream, text=text, reference_date=day))
    return next(t for t in tracker.events.values() if t.notice_stream == stream)


def mail(tracker, text=TEXT):
    head = "Date: Tue, 1 Dec 2026 09:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8"
    raw = f"{head}\r\n\r\n{text}"
    eml = base64.b64encode(raw.encode()).decode()
    commit(tracker, MailInput(kind="email", stream="thread", consent_ref="synthetic", eml=eml))
    return next(t for t in tracker.events.values() if t.notice_stream == "thread")


def store(tracker, task, *items):
    """Store a checklist with one route over the given items."""
    items = items or (FACULTY, CREDITS)
    content = written(items)
    request = tracker.checklist_request(task.id, task.version)
    draft = parse_draft(content, request)
    tracker.store_checklist(task.id, task.version, request, draft, "model")
    return tracker.events[task.id]


def written(items):
    return json.dumps({"items": list(items), "routes": [[item["id"] for item in items]]})


def submit(tracker, task, answers=None, **changes):
    values = {"version": task.version, "checklist": task.checklist.id, "answers": answers or YES}
    tracker.submit_checklist(task.id, ChecklistAnswers(**values | changes))
    return tracker.events[task.id]


def confirm(tracker, task, value):
    tracker.answer(task.id, Answer(version=task.version, field="applies", value=value))
    return tracker.events[task.id]


def test_only_a_web_task_can_ask(tracker):
    task = web(tracker)
    assert tracker.wants_checklist(task.id)
    letter = mail(tracker)
    assert not tracker.wants_checklist(letter.id)
    with pytest.raises(Conflict):
        tracker.checklist_request(letter.id, letter.version)
    with pytest.raises(UnknownEvent):
        tracker.checklist_request("0" * 20, 1)


def test_mail_in_the_basis_blocks_the_request(tracker):
    letter = mail(tracker)
    page = web(tracker, "Nộp đơn | Hạn 20/12/2026")
    tracker.merge(page.id, Merge(version=page.version, into=letter.id))
    (task,) = tracker.events.values()
    assert (task.source, task.decision.label) == ("web", "UNCLEAR")
    assert [notice.source for notice in task.basis] == ["email"]
    assert not tracker.wants_checklist(task.id)


def test_storing_keeps_the_version_and_history(tracker):
    task = web(tracker)
    stored = store(tracker, task)
    assert (stored.version, tracker.last_change) == (task.version, 1)
    assert stored.decision == task.decision
    assert not tracker.wants_checklist(task.id)
    assert tracker.checklist_request(task.id, task.version) is None


def test_storing_on_a_changed_task_conflicts(tracker):
    task = web(tracker)
    request = tracker.checklist_request(task.id, 1)
    draft = parse_draft(written([FACULTY, CREDITS]), request)
    tracker.edit(task.id, Edit(version=1, due=date(2026, 12, 20)))
    with pytest.raises(Conflict):
        tracker.store_checklist(task.id, 1, request, draft, "model")
    confirm(tracker, tracker.events[task.id], "yes")
    with pytest.raises(Conflict):
        tracker.store_checklist(task.id, 3, request, draft, "model")
    assert tracker.events[task.id].checklist is None


def test_submitting_decides_and_is_recorded(tracker):
    stored = store(tracker, web(tracker))
    task = submit(tracker, stored)
    assert (task.decision.label, task.decision.provider) == ("APPLIES", "student-checklist")
    assert task.prediction.label == "UNCLEAR"
    assert (task.version, tracker.changes[-1].kind) == (stored.version + 1, "reassessed")
    submit(tracker, task)
    assert (tracker.events[task.id], tracker.last_change) == (task, 2)
    assert submit(tracker, task, {"a": "no"}).decision.label == "NOT_APPLIES"


def test_submission_is_checked(tracker):
    task = web(tracker)
    draft_id = "0" * 20
    with pytest.raises(Conflict):
        tracker.submit_checklist(task.id, ChecklistAnswers(version=1, checklist=draft_id))
    stored = store(tracker, task)
    for wrong in ({"version": 2}, {"checklist": draft_id}):
        with pytest.raises(Conflict):
            submit(tracker, stored, **wrong)
    with pytest.raises(InvalidInput):
        submit(tracker, stored, {"x": "yes"})
    assert tracker.events[task.id] == stored
    revised = web(tracker, TEXT.replace("90", "100"))
    assert revised.checklist.outdated
    with pytest.raises(Conflict):
        submit(tracker, revised)


def test_unsure_about_the_task_still_offers_the_checklist(tracker):
    task = confirm(tracker, web(tracker), "unsure")
    assert task.question is None
    assert tracker.wants_checklist(task.id)


def test_the_newest_answer_decides(tracker):
    task = submit(tracker, store(tracker, web(tracker)))
    task = confirm(tracker, task, "no")
    assert (task.decision.label, task.decision.provider) == ("NOT_APPLIES", "student")
    task = submit(tracker, task)
    assert (task.decision.label, task.confirmation) == ("APPLIES", None)


def test_a_date_change_keeps_the_answers(tracker):
    old = submit(tracker, store(tracker, web(tracker)))
    task = web(tracker, "Gửi bài | K24\n" + TEXT.replace("18/", "22/"))
    task = tracker.events[old.id]
    assert (task.due, task.decision.label) == (date(2026, 12, 22), "APPLIES")
    assert task.checklist.submitted and task.checklist.answers == YES
    for item, before in zip(task.checklist.items, old.checklist.items, strict=True):
        assert item.start != before.start
        assert item.doc_id == task.doc_id
        assert task.text[item.start : item.end] == item.quote


def test_a_follow_up_without_details_keeps_the_answers(tracker):
    old = submit(tracker, store(tracker, web(tracker)))
    task = web(tracker, "Nộp đơn | Hạn 22/12/2026")
    assert task.checklist.submitted
    assert {item.doc_id for item in task.checklist.items} == {old.doc_id}


def test_a_wording_change_outdates_the_answers(tracker):
    submit(tracker, store(tracker, web(tracker)))
    task = web(tracker, TEXT.replace("90", "100"))
    assert (task.checklist.outdated, task.checklist.submitted) == (True, False)
    assert (task.decision.label, task.decision.provider) == ("UNCLEAR", "lightgbm")
    assert tracker.wants_checklist(task.id)
    credits = CREDITS | {"quote": "Nếu đủ 100 tín chỉ", "question": "Bạn đã đủ 100 tín chỉ?"}
    task = store(tracker, task, FACULTY, credits)
    assert (task.checklist.answers, task.checklist.submitted) == ({"a": "yes"}, False)
    assert task.decision.label == "UNCLEAR"


def test_a_vanished_quote_outdates_the_answers(tracker):
    extra = "Ghi chú | Chỉ nhận sinh viên năm cuối"
    final = {
        "id": "c",
        "quote": "Chỉ nhận sinh viên năm cuối",
        "question": "Bạn là sinh viên năm cuối?",
        "expects": "yes",
        "profile": None,
    }
    commit(tracker, WebInput(kind="web", stream="course", text=f"{TEXT}\n{extra}"))
    task = next(t for t in tracker.events.values() if t.action == "Nộp đơn")
    task = submit(tracker, store(tracker, task, FACULTY, CREDITS, final), YES | {"c": "yes"})
    assert task.decision.label == "APPLIES"
    commit(tracker, WebInput(kind="web", stream="course", text=TEXT))
    task = tracker.events[task.id]
    assert task.checklist.outdated and task.decision.label == "UNCLEAR"
    assert task.text == TEXT


def test_a_profile_change_recalculates_rule_items(tracker):
    text = "Nộp đơn | Sinh viên khóa 2022 trở về sau | Nếu đủ 90 tín chỉ"
    cohort = {
        "id": "a",
        "quote": "khóa 2022 trở về sau",
        "question": "Bạn nhập học từ năm 2022?",
        "expects": "yes",
        "profile": {"cohort_min": 2022},
    }
    tracker.replace_profile(Student(major="CNTT", cohort=2024))
    task = submit(tracker, store(tracker, web(tracker, text), cohort, CREDITS), {"b": "yes"})
    assert task.decision.label == "APPLIES"
    tracker.replace_profile(Student(major="CNTT", cohort=2021))
    assert tracker.events[task.id].decision.label == "NOT_APPLIES"


def test_a_merge_drops_the_folded_checklist(tracker):
    kept = submit(tracker, store(tracker, web(tracker)))
    other = web(tracker, TEXT.replace("18/", "20/"), "office")
    other = submit(tracker, store(tracker, other), {"a": "no"})
    tracker.merge(other.id, Merge(version=other.version, into=kept.id))
    (task,) = tracker.events.values()
    assert (task.checklist.answers, task.decision.label) == (YES, "APPLIES")

    plain = timeline()
    target = web(plain)
    other = submit(plain, store(plain, web(plain, TEXT.replace("18/", "20/"), "office")))
    plain.merge(other.id, Merge(version=other.version, into=target.id))
    (task,) = plain.events.values()
    assert (task.checklist, task.decision.label) == (None, "UNCLEAR")


def test_checklists_survive_a_restart_and_older_snapshots_load(tracker):
    task = submit(tracker, store(tracker, web(tracker)))
    web(tracker, "Nộp đơn | Hạn 22/12/2026")
    saved = tracker.snapshot().model_dump(mode="json")
    restored = Timeline.restore(Snapshot.model_validate(saved), model())
    assert restored.events == tracker.events
    (old,) = saved["events"]
    del old["checklist"], old["basis"][0]["source"]
    restored = Timeline.restore(Snapshot.model_validate(saved), model())
    task = restored.events[task.id]
    assert (task.checklist, task.basis[0].source) == (None, None)


def test_the_detail_names_what_the_profile_answers(tracker):
    item = FACULTY | {"profile": {"majors": ["CNTT"]}}
    task = store(tracker, web(tracker), item, CREDITS)
    assert tracker.detail(task.id).profile_answers == {"a": "yes"}
    tracker.replace_profile(Student())
    assert tracker.detail(task.id).profile_answers == {}


def test_a_draft_for_a_removed_task_does_not_fit_its_successor(tracker):
    task = web(tracker, "Nộp đơn | Sinh viên Khoa CNTT")
    request = tracker.checklist_request(task.id, task.version)
    draft = parse_draft(written([FACULTY]), request)
    tracker.remove(task.id, task.version)
    again = web(tracker)
    assert (again.id, again.version) == (task.id, task.version)
    with pytest.raises(Conflict):
        tracker.store_checklist(task.id, task.version, request, draft, "model")
    assert tracker.events[task.id].checklist is None


def test_a_closed_task_asks_nothing(tracker):
    task = web(tracker)
    tracker.edit(task.id, Edit(version=task.version, status="done"))
    assert not tracker.wants_checklist(task.id)
    tracker.edit(task.id, Edit(version=task.version + 1, status="open"))
    assert tracker.wants_checklist(task.id)


def test_unclear_mail_from_an_older_snapshot_applies(tracker):
    task = mail(tracker)
    saved = tracker.snapshot().model_dump(mode="json")
    (old,) = saved["events"]
    old["question"] = {"field": "applies", "prompt": "Việc này có áp dụng cho bạn không?"}

    def fail(row):
        raise AssertionError("Loading a timeline scores nothing")

    for provider in ("lightgbm", "mail-recipient"):
        old["decision"] = {"label": "UNCLEAR", "provider": provider}
        restored = Timeline.restore(Snapshot.model_validate(saved), fail)
        (event,) = restored.events.values()
        assert (event.decision, event.question) == (task.decision, None)
        # The rule of an earlier version is no scorer result.
        kept = event.prediction and event.prediction.provider
        assert kept == ("lightgbm" if provider == "lightgbm" else None)
    for provider in ("lightgbm", "student"):
        old["decision"] = {"label": "NOT_APPLIES", "provider": provider}
        restored = Timeline.restore(Snapshot.model_validate(saved), fail)
        assert restored.events[task.id].decision.label == "NOT_APPLIES"


@pytest.mark.parametrize("status", [True, False])
def test_same_remote_evidence_keeps_confirmations_with_checklist(tracker, status):
    from smartnotice.app.bamibert import _annotation
    from smartnotice.app.contracts import Seen

    line = "Nộp đơn | Sinh viên Khoa CNTT | " + (
        "đã bị hủy" if status else "Hạn 20/12/2026 hoặc 25/12/2026"
    )

    def ingest(text):
        notice = prepare_input(WebInput(kind="web", stream="course", text=text))

        def span(value, label):
            i = notice.text.index(value)
            return dict(start=i, end=i + len(value), text=value, label=label)

        args = (
            []
            if status
            else [
                dict(
                    **span(day + "/12/2026", "TIME"),
                    role="DEADLINE",
                    date="2026-12-" + day,
                    inferred_year=False,
                )
                for day in ("20", "25")
            ]
        )
        args.append(dict(**span(FACULTY["quote"], "AUDIENCE"), role="AUDIENCE"))
        event = dict(action=span("Nộp đơn", "ACTION"), arguments=args)
        tracker.commit("course", notice, _annotation(notice, {"events": [event]}), remote=True)
        return next(iter(tracker.events.values()))

    extra = "Nếu đủ 90 tín chỉ"
    task = ingest(line + "\n" + extra)
    if status:
        assert task.status_review
        tracker.acknowledge(task.id, Seen(version=1, confirm_status_review=True))
    else:
        assert task.review_dates == ["due"]
        tracker.edit(task.id, Edit(version=1, due=date(2026, 12, 25)))
    checked = store(tracker, tracker.events[task.id], FACULTY, CREDITS)
    repeated = ingest(line + "\n" + extra + "\nLiên hệ phòng đào tạo.")
    assert not repeated.status_review and not repeated.review_dates
    assert repeated == checked
    expired = ingest(line)
    assert expired.checklist.outdated and expired.version == checked.version + 1
    assert not expired.status_review and not expired.review_dates
    assert expired.due == checked.due
