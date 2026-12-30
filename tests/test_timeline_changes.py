"""Check how the timeline follows rescheduled, postponed, cancelled and merged events.

Every notice here is invented and uses the pipe-delimited demo format.
"""

import base64

import pytest
from fastapi.testclient import TestClient
from smartnotice.app.api import create_app
from smartnotice.app.contracts import Merge, WebInput
from smartnotice.app.decisions import demo_decision
from smartnotice.app.errors import SessionFull
from smartnotice.app.timeline import Timeline
from smartnotice.schemas import Annotation, Argument, Event, Span

SEMINAR = "Hội thảo AI | K24 | Diễn ra 20/12/2026 | Hội trường A"


def _session(client, **options):
    response = client.post("/v1/demo", json={"empty": True} | options)
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


@pytest.fixture
def client():
    with TestClient(create_app()) as api:
        api.headers.update(_session(api))
        api.put("/v1/profile", json={"cohort": 2024})
        yield api


def _post(client, text, stream="faculty"):
    response = client.post("/v1/notices", json={"stream": stream, "kind": "web", "text": text})
    assert response.status_code == 200, response.text
    return response.json()


def _mail(client, text, day, stream="thread"):
    raw = f"Date: {day} 09:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{text}"
    payload = {
        "kind": "email",
        "stream": stream,
        "consent_ref": "synthetic",
        "eml": base64.b64encode(raw.encode()).decode(),
    }
    response = client.post("/v1/notices", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_start_and_event_dates_order_the_timeline(client):
    board = _post(
        client,
        "Đăng ký thi | K24 | Bắt đầu 10/12/2026 | Hạn 30/12/2026\n" + SEMINAR,
    )
    first, second = board["events"]
    assert (first["action"], first["event_date"], first["due"]) == (
        "Hội thảo AI",
        "2026-12-20",
        None,
    )
    assert (second["start"], second["due"]) == ("2026-12-10", "2026-12-30")
    assert {s["label"] for s in second["spans"]} >= {"ACTION", "TIME"}


def test_reschedules_raise_alerts_until_the_user_acknowledges_them(client):
    (event,) = _post(client, SEMINAR)["events"]
    later = _post(client, SEMINAR.replace("20/12", "27/12"))
    (event,) = later["events"]
    assert event["event_date"] == "2026-12-27"
    assert event["attention"] == ["later"]
    assert later["changes"][-1]["alerts"] == ["later"]
    earlier = _post(client, SEMINAR.replace("20/12", "15/12"))["events"][0]
    assert earlier["attention"] == ["earlier", "later"]
    url = f"/v1/events/{event['id']}/seen"
    assert client.post(url, json={"version": 1}).status_code == 409
    seen = client.post(url, json={"version": earlier["version"]}).json()["events"][0]
    assert seen["attention"] == [] and seen["version"] == earlier["version"]


def test_short_postponement_keeps_audience_and_drops_the_old_date(client):
    _post(client, SEMINAR)
    board = _post(client, "Hội thảo AI | Tạm hoãn")
    (event,) = board["events"]
    assert event["source_status"] == "postponed"
    assert event["status_text"] == "tạm hoãn"
    assert event["event_date"] is None
    assert event["audience"] == ["K24"] and event["channel"] == ["Hội trường A"]
    assert event["decision"]["label"] == "APPLIES"
    (basis,) = event["basis"]
    assert basis["text"][: len(SEMINAR)] == SEMINAR
    for span in basis["spans"]:
        assert basis["text"][span["start"] : span["end"]] == span["text"]
    assert board["changes"][-1]["alerts"] == ["postponed"]
    resumed = _post(client, "Hội thảo AI | Diễn ra 08/01/2027")["events"][0]
    assert resumed["source_status"] == "scheduled"
    assert resumed["attention"] == ["resumed"]
    assert resumed["audience"] == ["K24"]


def test_cancellation_words_inside_actions_or_conditions_do_not_cancel(client):
    board = _post(
        client,
        "Hủy học phần | K24 | Hạn 20/12/2026\n"
        "Đóng học phí | K24 | Hạn 22/12/2026 | Nếu không sẽ bị hủy đăng ký",
    )
    assert [e["source_status"] for e in board["events"]] == ["scheduled", "scheduled"]
    _post(client, SEMINAR)
    cancelled = _post(client, "Hội thảo AI | K24 | Hủy")
    event = next(e for e in cancelled["events"] if e["action"] == "Hội thảo AI")
    assert event["source_status"] == "cancelled"
    assert event["event_date"] == "2026-12-20"
    assert cancelled["changes"][-1]["alerts"] == ["cancelled"]


def test_undated_cancellation_keeps_the_known_date_until_the_school_resumes(client):
    _post(client, SEMINAR)
    first = _post(client, "Hội thảo AI | Hủy")["events"][0]
    again = _post(client, "Hội thảo AI | Đã hủy")["events"][0]
    for event in (first, again):
        assert event["source_status"] == "cancelled"
        assert event["event_date"] == "2026-12-20"
        assert event["attention"] == ["cancelled"]
    resumed = _post(client, "Hội thảo AI | Diễn ra 29/12/2026")["events"][0]
    assert resumed["source_status"] == "scheduled"
    assert resumed["event_date"] == "2026-12-29"


def test_undated_cancellation_keeps_a_manual_date(client):
    (event,) = _post(client, SEMINAR)["events"]
    client.patch(f"/v1/events/{event['id']}", json={"version": 1, "event_date": "2026-12-28"})
    cancelled = _post(client, "Hội thảo AI | Hủy")["events"][0]
    assert cancelled["event_date"] == "2026-12-28"
    assert cancelled["edited"] == ["event_date"]
    assert cancelled["attention"] == ["cancelled"]


def test_older_mail_arriving_late_is_recorded_but_not_applied(client):
    text = "Nộp báo cáo | K24 | Hạn 20/12/2026"
    _mail(client, text, "Tue, 1 Dec 2026")
    newer = _mail(client, text.replace("20/12", "27/12"), "Sat, 5 Dec 2026")
    board = _mail(client, text.replace("20/12", "18/12"), "Thu, 3 Dec 2026")
    assert board["events"] == newer["events"]
    change = board["changes"][-1]
    assert change["kind"] == "ignored"
    assert change["version"] == 2
    assert change["after"]["due"] == "2026-12-18"
    assert change["after"]["reference_date"] == "2026-12-03"


def test_school_reschedule_overrides_a_manual_date_and_says_so(client):
    (event,) = _post(client, "Nộp báo cáo | K24 | Hạn 20/12/2026 | Moodle")["events"]
    url = "/v1/events/" + event["id"]
    edited = client.patch(url, json={"version": 1, "due": "2026-12-19"}).json()["events"][0]
    assert edited["edited"] == ["due"]
    kept = _post(client, "Nộp báo cáo | K24 | Hạn 20/12/2026 | Email")["events"][0]
    assert kept["due"] == "2026-12-19" and kept["edited"] == ["due"]
    moved = _post(client, "Nộp báo cáo | K24 | Hạn 26/12/2026 | Email")
    (task,) = moved["events"]
    assert task["due"] == "2026-12-26" and task["edited"] == []
    assert moved["changes"][-1]["alerts"] == ["edit_overridden", "later"]
    assert moved["changes"][-1]["before"]["due"] == "2026-12-19"


def test_follow_up_in_another_stream_is_suggested_then_merged(client):
    (target,) = _post(client, "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo")["events"]
    board = _post(client, "Đăng ký học phần học kỳ 2 | Hạn 25/12/2026", stream="mail-2")
    follow = next(e for e in board["events"] if e["id"] != target["id"])
    assert follow["suggestion"] == {"event_id": target["id"], "action": "Đăng ký học phần"}
    url = f"/v1/events/{follow['id']}/merge"
    assert client.post(url, json={"version": 1, "into": follow["id"]}).status_code == 409
    merged = client.post(url, json={"version": 1, "into": target["id"]}).json()
    (event,) = merged["events"]
    assert event["id"] == target["id"] and event["version"] == 2
    assert event["action"] == "Đăng ký học phần"
    assert event["due"] == "2026-12-25" and event["audience"] == ["K24"]
    assert event["merged"] == [follow["id"]]
    assert merged["changes"][-1]["kind"] == "merged"
    again = _post(client, "Đăng ký học phần học kỳ 2 | Hạn 15/12/2026", stream="mail-2")
    (event,) = again["events"]
    assert event["version"] == 3 and event["attention"] == ["earlier", "later"]


def test_user_can_keep_a_suggested_event_separate(client):
    _post(client, "Nộp hồ sơ học bổng | K24 | Hạn 23/12/2026")
    board = _post(client, "Nộp hồ sơ học bổng đợt 2 | K24 | Hạn 05/01/2027", stream="other")
    follow = next(e for e in board["events"] if e["suggestion"])
    url = f"/v1/events/{follow['id']}/separate"
    result = client.post(url, json={"version": 1}).json()
    assert all(e["suggestion"] is None for e in result["events"])
    assert client.post(url, json={"version": 1}).status_code == 409


def test_edits_cover_every_date_field(client):
    (event,) = _post(client, SEMINAR)["events"]
    patch = {"version": 1, "event_date": "2026-12-21", "start": "2026-12-01"}
    task = client.patch("/v1/events/" + event["id"], json=patch).json()["events"][0]
    assert task["edited"] == ["start", "event_date"]
    assert (task["start"], task["event_date"]) == ("2026-12-01", "2026-12-21")


def test_one_event_calendar_export_lists_each_date(client):
    (event,) = _post(client, "Đăng ký thi | K24 | Bắt đầu 10/12/2026 | Hạn 30/12/2026")["events"]
    response = client.get(f"/v1/events/{event['id']}/calendar")
    assert response.headers["content-type"].startswith("text/calendar")
    body = response.text
    assert body.count("BEGIN:VEVENT") == 2
    assert "DTSTART;VALUE=DATE:20261210" in body and "DTEND;VALUE=DATE:20261231" in body
    assert "SUMMARY:Hạn: Đăng ký thi" in body
    assert f"UID:{event['id']}-due@smartnotice.invalid" in body
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    (undated,) = [
        e
        for e in _post(client, "Gửi minh chứng | K24")["events"]
        if e["action"] == "Gửi minh chứng"
    ]
    assert client.get(f"/v1/events/{undated['id']}/calendar").status_code == 422


def test_demo_feeds_show_postponement_and_a_merge_suggestion(client):
    client.headers.update(_session(client, empty=False))
    board = client.get("/v1/timeline").json()
    assert sorted(board["pending_feeds"]) == ["email", "email", "web", "web"]
    for source in ("web", "web", "email", "email"):
        board = client.post(f"/v1/watchers/{source}/poll").json()
    assert board["pending_feeds"] == []
    by_action = {e["action"]: e for e in board["events"]}
    assert by_action["Nộp hồ sơ học bổng"]["source_status"] == "postponed"
    follow = by_action["Đánh giá môn học kỳ 1"]
    assert follow["suggestion"]["event_id"] == by_action["Đánh giá môn học"]["id"]
    merged = client.post(
        f"/v1/events/{follow['id']}/merge",
        json={"version": follow["version"], "into": follow["suggestion"]["event_id"]},
    ).json()
    event = next(e for e in merged["events"] if e["action"] == "Đánh giá môn học")
    assert event["due"] == "2026-12-24" and event["attention"] == ["earlier"]
    assert client.post("/v1/watchers/web/poll").json() == merged


def _event(board, action):
    return next(e for e in board["events"] if e["action"] == action)


def test_actions_listed_by_one_stream_are_never_merged(client):
    page = "Đăng ký học phần | K24 | Hạn 20/12/2026"
    extra = "Đăng ký học phần bổ sung | K24 | Hạn 25/12/2026"
    _post(client, page)
    board = _post(client, page + "\n" + extra)
    target, follow = _event(board, "Đăng ký học phần"), _event(board, "Đăng ký học phần bổ sung")
    assert follow["suggestion"] is None
    body = {"version": 1, "into": target["id"]}
    assert client.post(f"/v1/events/{follow['id']}/merge", json=body).status_code == 409
    board = _post(client, page + "\n" + extra.replace("25/", "28/"))
    assert _event(board, "Đăng ký học phần bổ sung")["due"] == "2026-12-28"


def test_one_stream_cannot_merge_two_actions_into_the_same_event(client):
    target = _post(client, "Đăng ký học phần | K24 | Hạn 20/12/2026")["events"][0]
    page = "Đăng ký học phần đợt 1 | Hạn 21/12/2026\nĐăng ký học phần đợt 2 | Hạn 25/12/2026"
    board = _post(client, page, stream="mail")
    first, second = _event(board, "Đăng ký học phần đợt 1"), _event(board, "Đăng ký học phần đợt 2")
    body = {"version": 1, "into": target["id"]}
    assert client.post(f"/v1/events/{first['id']}/merge", json=body).status_code == 200
    assert client.post(f"/v1/events/{second['id']}/merge", json=body).status_code == 409
    board = _post(client, page.replace("25/", "28/"), stream="mail")
    assert _event(board, "Đăng ký học phần đợt 2")["due"] == "2026-12-28"


def test_failed_merge_leaves_the_workspace_unchanged():
    tracker = Timeline(demo_decision)
    for stream, text in (
        ("course", "Đăng ký học phần | K24 | Hạn 18/12/2026"),
        ("mail", "Đăng ký học phần học kỳ 2 | Hạn 20/12/2026"),
    ):
        tracker.replay(WebInput(kind="web", stream=stream, text=text))
    target, follow = tracker.board().events
    tracker.changes += [tracker.changes[-1]] * 298
    before = tracker.snapshot()
    with pytest.raises(SessionFull):
        tracker.merge(follow.id, Merge(version=1, into=target.id))
    assert tracker.snapshot() == before


@pytest.mark.parametrize(
    ("first", "notice", "field", "day"),
    [
        (SEMINAR, "Hội thảo AI | K24 | Hoãn sang 15/01/2027", "event_date", "2027-01-15"),
        (SEMINAR, "Hội thảo AI | Dời từ 20/12/2026 sang 27/12/2026", "event_date", "2026-12-27"),
        (
            "Hội thảo AI | K24 | Hạn 20/12/2026",
            "Hội thảo AI | Dời đến 30/12/2026",
            "due",
            "2026-12-30",
        ),
    ],
)
def test_reschedule_wording_moves_the_known_date(client, first, notice, field, day):
    _post(client, first)
    (event,) = _post(client, notice)["events"]
    assert event["source_status"] == "scheduled"
    assert {name: event[name] for name in ("due", "start", "event_date") if event[name]} == {
        field: day
    }
    assert event["attention"] == ["later"]
    assert event["audience"] == ["K24"]


@pytest.mark.parametrize(
    ("note", "day"),
    [
        ("Gia hạn đến 30/12/2026", "2026-12-30"),
        ("Được gia hạn 30/12/2026", "2026-12-30"),
        ("Hạn nộp được gia hạn đến 30/12/2026", "2026-12-30"),
        ("Dời lịch: 30/12/2026", "2026-12-30"),
        ("Dời sang 14.30 ngày 30/12/2026", "2026-12-30"),
        ("Hoãn đến 15.01.2027", "2027-01-15"),
        ("Hạn 15.01.2027", "2027-01-15"),
    ],
)
def test_extension_and_date_formats_keep_the_new_deadline(client, note, day):
    _post(client, "Nộp hồ sơ | K24 | Hạn 20/12/2026")
    (event,) = _post(client, "Nộp hồ sơ | " + note)["events"]
    assert (event["due"], event["event_date"]) == (day, None)
    assert event["source_status"] == "scheduled" and event["attention"] == ["later"]
    assert event["audience"] == ["K24"] and event["decision"]["label"] == "APPLIES"


def test_reschedule_after_a_postponement_restores_the_deadline(client):
    _post(client, "Nộp hồ sơ | K24 | Hạn 20/12/2026")
    _post(client, "Nộp hồ sơ | Tạm hoãn")
    (event,) = _post(client, "Nộp hồ sơ | Dời đến 30/12/2026")["events"]
    assert (event["due"], event["event_date"]) == ("2026-12-30", None)
    assert event["attention"] == ["resumed"]


def test_postponement_naming_only_the_old_date_has_no_new_date(client):
    _post(client, SEMINAR)
    (event,) = _post(client, "Hội thảo AI | Hoãn buổi ngày 20/12/2026")["events"]
    assert event["source_status"] == "postponed" and event["event_date"] is None


@pytest.mark.parametrize(
    ("note", "status"),
    [
        ("Dừng", "postponed"),
        ("Đã dừng", "postponed"),
        ("Thông báo sau", "postponed"),
        ("Lịch mới sẽ thông báo sau", "postponed"),
        ("Bãi bỏ", "cancelled"),
        ("Đã bị hủy", "cancelled"),
    ],
)
def test_status_words_match_between_parser_and_timeline(client, note, status):
    _post(client, SEMINAR)
    (event,) = _post(client, "Hội thảo AI | " + note)["events"]
    assert event["source_status"] == status
    assert event["audience"] == ["K24"] and event["channel"] == ["Hội trường A"]
    assert event["decision"]["label"] == "APPLIES"


def test_cancellation_words_inside_audience_or_channel_do_not_cancel(client):
    board = _post(
        client,
        "Hoàn học phí | Sinh viên hủy học phần | Hạn 20/12/2026 | Moodle\n"
        "Nộp đơn | K24 | Hạn 22/12/2026 | Cổng hủy học phần",
    )
    assert [e["source_status"] for e in board["events"]] == ["scheduled", "scheduled"]
    cancelled = _post(client, "Nộp đơn | K24 | Hạn 22/12/2026 | Đợt này đã hủy")
    assert _event(cancelled, "Nộp đơn")["source_status"] == "cancelled"


def test_dropped_date_without_a_status_word_raises_an_alert(client):
    _post(client, "Xác nhận thực tập | K24 | Hạn 21/12/2026")
    board = _post(client, "Xác nhận thực tập | K24 | Biểu mẫu")
    (event,) = board["events"]
    assert event["due"] is None and event["source_status"] == "scheduled"
    assert event["attention"] == board["changes"][-1]["alerts"] == ["removed"]
    (event,) = _post(client, "Xác nhận thực tập | K24 | Hạn 23/12/2026")["events"]
    assert event["attention"] == []


def test_merge_keeps_a_date_the_user_corrected_first(client):
    (target,) = _post(client, "Đăng ký học phần | K24 | Hạn 18/12/2026")["events"]
    text = "Đăng ký học phần học kỳ 2 | {} | Hạn 25/12/2026"
    follow = _event(_post(client, text.format("K24"), "mail"), "Đăng ký học phần học kỳ 2")
    url = "/v1/events/" + follow["id"]
    client.patch(url, json={"version": 1, "due": "2026-12-24"}).raise_for_status()
    body = {"version": 2, "into": target["id"]}
    (event,) = client.post(url + "/merge", json=body).json()["events"]
    assert event["due"] == "2026-12-24" and event["edited"] == ["due"]
    (event,) = _post(client, text.format("K24, K25"), "mail")["events"]
    assert event["due"] == "2026-12-24" and event["edited"] == ["due"]
    assert "edit_overridden" not in event["attention"]


def test_correction_survives_a_cancellation_that_the_school_reverses(client):
    (event,) = _post(client, "Nộp báo cáo | K24 | Hạn 20/12/2026")["events"]
    client.patch("/v1/events/" + event["id"], json={"version": 1, "due": "2026-12-19"})
    _post(client, "Nộp báo cáo | Hủy")
    (event,) = _post(client, "Nộp báo cáo | K24 | Hạn 20/12/2026 | Moodle")["events"]
    assert event["due"] == "2026-12-19" and event["edited"] == ["due"]
    assert event["attention"] == ["resumed"]


@pytest.mark.parametrize(("role", "status"), [("EVENT_TIME", 200), ("DEADLINE", 409)])
def test_repeated_dates_use_the_earliest_except_for_deadlines(role, status):
    def extract(notice):
        parts = {
            "s0": ("ACTION", "Thi"),
            "s1": ("TIME", "11/01/2027"),
            "s2": ("TIME", "10/01/2027"),
        }
        spans = []
        for span_id, (label, value) in parts.items():
            start = notice.text.index(value)
            spans.append(
                Span(span_id=span_id, label=label, text=value, start=start, end=start + len(value))
            )
        days = {"s1": "2027-01-11", "s2": "2027-01-10"}
        event = Event(
            event_id="e0",
            action_span_id="s0",
            arguments=[
                Argument(span_id=key, role=role, normalized_date=day) for key, day in days.items()
            ],
            evidence_sentence_ids=[notice.sentences[0].sentence_id],
        )
        return Annotation(doc_id=notice.doc_id, annotator_id="stub", spans=spans, events=[event])

    with TestClient(create_app(extract=extract)) as api:
        api.headers.update(_session(api))
        body = {"stream": "exam", "kind": "web", "text": "Thi 11/01/2027 và 10/01/2027"}
        response = api.post("/v1/notices", json=body)
        assert response.status_code == status
        if status == 200:
            assert response.json()["events"][0]["event_date"] == "2027-01-10"


def test_calendar_export_accepts_the_last_supported_date(client):
    (event,) = _post(client, SEMINAR)["events"]
    url = "/v1/events/" + event["id"]
    client.patch(url, json={"version": 1, "event_date": "9999-12-31"}).raise_for_status()
    response = client.get(url + "/calendar")
    assert response.status_code == 200 and "DTSTART;VALUE=DATE:99991231" in response.text
