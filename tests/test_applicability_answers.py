"""Check how the timeline records, keeps and drops a student's answers.

Every notice here is invented and uses the pipe-delimited demo format.
"""

import base64

import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app.api import create_app
from smartnotice.app.contracts import Answer, Merge, Snapshot, Student, Task, WebInput
from smartnotice.app.decisions import LightGBMAdapter, demo_decision
from smartnotice.app.ical import subscribed
from smartnotice.app.timeline import Timeline

MATH = "Nộp đơn | Sinh viên Khoa Toán | Hạn 18/12/2026"


def fixed(*scores):
    return LightGBMAdapter(lambda row: scores, threshold=0.9608)


UNSURE = fixed(0.1, 0.1, 0.8)


def evidence(task, label):
    """Return the span texts for one label from the latest and the earlier notices."""
    notices = [task, *task["basis"]]
    for notice in notices:
        for span in notice["spans"]:
            assert notice["text"][span["start"] : span["end"]] == span["text"]
    return [s["text"] for notice in notices for s in notice["spans"] if s["label"] == label]


class Api:
    """Hold one empty demo and post notices, answers and profiles to it."""

    def __init__(self, client):
        self.client = client
        token = client.post("/v1/demo", json={"empty": True}).json()["token"]
        self.headers = {"Authorization": "Bearer " + token}

    def send(self, method, path, body=None):
        return self.client.request(method, path, json=body, headers=self.headers)

    def board(self):
        return self.full(self.send("GET", "/v1/timeline"))

    def full(self, response):
        return expand(self.client, response, self.headers)

    def post(self, text, stream="course", day=None):
        body = {"kind": "web", "stream": stream, "text": text, "reference_date": day}
        response = self.send("POST", "/v1/notices", body)
        return self.full(response)["events"]

    def mail(self, text, day):
        raw = f"Date: {day} 09:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{text}"
        eml = base64.b64encode(raw.encode()).decode()
        body = {"kind": "email", "stream": "thread", "consent_ref": "synthetic", "eml": eml}
        response = self.send("POST", "/v1/notices", body)
        return self.full(response)["events"]

    def try_answer(self, event, field, value):
        body = {"version": event["version"], "field": field, "value": value}
        return self.send("POST", f"/v1/events/{event['id']}/answer", body)

    def answer(self, event, field, value):
        response = self.try_answer(event, field, value)
        return next(e for e in self.full(response)["events"] if e["id"] == event["id"])


@pytest.fixture
def open_api():
    clients = []

    def start(predict=UNSURE):
        client = TestClient(create_app(predict=predict))
        clients.append(client)
        client.__enter__()
        return Api(client)

    yield start
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def api(open_api):
    return open_api()


def test_confirmation_decides_one_task_and_can_be_changed(api):
    event, other = api.post(MATH + "\nGửi bài | Sinh viên Khoa Toán | Hạn 20/12/2026")
    first = api.answer(event, "applies", "yes")
    assert first["decision"] == {
        "label": "APPLIES",
        "provider": "student",
        "confidence": None,
        "lean": None,
    }
    assert first["prediction"]["label"] == "UNCLEAR"
    board = api.board()
    assert next(e for e in board["events"] if e["id"] == other["id"]) == other
    assert board["changes"][-1]["kind"] == "reassessed"
    second = api.answer(first, "applies", "no")
    assert second["decision"]["label"] == "NOT_APPLIES"
    third = api.answer(second, "applies", "unsure")
    assert (third["decision"]["provider"], third["question"]) == ("lightgbm", None)
    assert third["prediction"] is None
    assert api.answer(third, "applies", "yes")["decision"]["label"] == "APPLIES"


def test_repeated_answer_changes_nothing(api):
    (event,) = api.post(MATH)
    first = api.answer(event, "applies", "yes")
    before = api.board()
    assert api.answer(first, "applies", "yes") == first
    assert api.board() == before


def test_answers_are_refused_when_stale_or_not_asked(open_api):
    api = open_api()
    (event,) = api.post("Nộp đơn | K24")
    assert event["question"]["field"] == "cohort"
    before = api.board()
    assert api.try_answer(event | {"version": 2}, "applies", "yes").status_code == 409
    assert api.try_answer(event, "major", "CNTT").status_code == 409
    assert api.board() == before

    firm = open_api(fixed(0.98, 0.01, 0.01))
    (event,) = firm.post("Nộp đơn | K24")
    before = firm.board()
    assert firm.try_answer(event, "applies", "no").status_code == 409
    assert firm.board() == before


def test_profile_question_can_be_answered_for_one_task_only(api):
    (event,) = api.post("Nộp đơn | K24")
    assert event["question"]["field"] == "cohort"
    assert api.answer(event, "applies", "yes")["decision"]["provider"] == "student"
    assert api.board()["profile"]["cohort"] is None


@pytest.mark.parametrize(
    ("revision", "kept"),
    [
        ("Nộp đơn | Sinh viên Khoa Toán | Hạn 22/12/2026", True),
        ("Nộp đơn | sinh viên  khoa toán | Hạn 22/12/2026", True),
        ("Nộp đơn | Sinh viên Khoa Lý | Hạn 18/12/2026", False),
        ("Nộp đơn | Sinh viên Khoa Toán | Hạn 18/12/2026 | Nếu đủ tín chỉ", False),
    ],
)
def test_answer_survives_a_date_change_but_not_new_wording(api, revision, kept):
    (event,) = api.post(MATH)
    api.answer(event, "applies", "yes")
    (revised,) = api.post(revision)
    assert revised["version"] == 3
    if kept:
        assert (revised["confirmation"], revised["decision"]["provider"]) == ("yes", "student")
    else:
        assert revised["confirmation"] is None
        assert revised["question"]["field"] == "applies"


def test_merge_keeps_the_target_answer_only(api):
    def merge(target, folded):
        body = {"version": folded["version"], "into": target["id"]}
        response = api.send("POST", f"/v1/events/{folded['id']}/merge", body)
        return next(e for e in api.full(response)["events"] if e["id"] == target["id"])

    (target,) = api.post(MATH, "faculty")
    folded = next(
        e for e in api.post(MATH.replace("18/", "22/"), "office") if e["due"][-2:] == "22"
    )
    target = api.answer(target, "applies", "yes")
    folded = api.answer(folded, "applies", "no")
    merged = merge(target, folded)
    assert merged["due"] == "2026-12-22"
    assert (merged["decision"]["label"], merged["decision"]["provider"]) == ("APPLIES", "student")

    target = next(e for e in api.post("Thi thử | Lớp A", "exam") if e["action"] == "Thi thử")
    folded = next(
        e for e in api.post("Thi thử | Lớp A | Hạn 23/12/2026", "hall") if e["stream"] == "hall"
    )
    folded = api.answer(folded, "applies", "yes")
    merged = merge(target, folded)
    assert merged["confirmation"] is None
    assert merged["question"]["field"] == "applies"


def test_profile_change_leaves_a_confirmed_task_decided(api):
    (event,) = api.post("Nộp đơn | K24")
    answered = api.answer(event, "applies", "no")
    (after,) = api.full(api.send("PUT", "/v1/profile", {"cohort": 2024}))["events"]
    assert after["decision"] == answered["decision"]


def test_rescoring_records_label_changes_only(open_api):
    def scores(row):
        unsure = 0.5 + ((row["cohort"] or 2000) - 2000) / 100
        return (1 - unsure) / 2, (1 - unsure) / 2, unsure

    api = open_api(LightGBMAdapter(scores, threshold=0.9608))
    api.post("\n".join(f"Việc số {n} | Sinh viên Khoa Toán" for n in range(20)))
    for cohort in range(2000, 2030):
        assert api.send("PUT", "/v1/profile", {"cohort": cohort}).status_code == 200
    board = api.board()
    assert len(board["changes"]) == len(board["events"]) == 20
    assert {e["version"] for e in board["events"]} == {1}
    for event in board["events"]:
        assert event["decision"]["confidence"] == pytest.approx(0.79)


def test_workspace_saved_before_answers_existed_still_loads():
    tracker = Timeline(UNSURE)
    tracker.replay(WebInput(kind="web", stream="course", text=MATH))
    old = tracker.snapshot().model_dump(mode="json")
    (task,) = old["events"]
    del task["confirmation"], task["prediction"], task["decision"]["lean"]
    task["question"] = None
    for change in old["changes"]:
        del change["after"]["decision"]["lean"]
    tracker = Timeline.restore(Snapshot.model_validate(old), UNSURE)
    tracker.answer(task["id"], Answer(version=1, field="applies", value="yes"))
    assert tracker.events[task["id"]].decision.provider == "student"


def test_saved_cohort_question_still_loads():
    tracker = Timeline(UNSURE)
    tracker.replay(WebInput(kind="web", stream="course", text="Nộp đơn | K24"))
    old = tracker.snapshot().model_dump(mode="json")
    del old["events"][0]["question"]["options"]
    tracker = Timeline.restore(Snapshot.model_validate(old), UNSURE)
    (event_id,) = tracker.events
    tracker.answer(event_id, Answer(version=1, field="cohort", value=2024))
    assert tracker.profile.cohort == 2024


def test_workspace_saved_with_one_earlier_notice_still_loads():
    tracker = Timeline(UNSURE)
    tracker.replay(WebInput(kind="web", stream="course", text="Nộp đơn | K24"))
    tracker.replay(WebInput(kind="web", stream="course", text="Nộp đơn | Hạn 22/12/2026"))
    old = tracker.snapshot().model_dump(mode="json")
    (basis,) = old["events"][0]["basis"]
    del basis["reference_date"]
    for saved, count in ((basis, 1), (None, 0)):
        old["events"][0]["basis"] = saved
        (task,) = Snapshot.model_validate(old).events
        assert len(task.basis) == count


def test_profile_names_become_codes(api):
    board = api.full(api.send("PUT", "/v1/profile", {"major": "Công nghệ thông tin"}))
    assert board["profile"]["major"] == "CNTT"


def test_follow_up_mail_keeps_the_thread_audience(api):
    api.mail("Nộp đơn | K24 | Hạn 18/12/2026", "Tue, 1 Dec 2026")
    (task,) = api.mail("Nộp đơn | Hạn 22/12/2026", "Wed, 2 Dec 2026")
    assert task["due"] == "2026-12-22"
    assert (task["audience"], task["decision"]["provider"]) == (["K24"], "mail-recipient")


@pytest.mark.parametrize("extra", ["Nộp qua cổng", "Hồ sơ gồm đơn", "Nếu đủ tín chỉ"])
def test_follow_up_mail_with_other_details_keeps_the_thread_audience(open_api, extra):
    api = open_api(fixed(0.01, 0.98, 0.01))
    api.mail("Nộp đơn | K24 | Hạn 18/12/2026", "Tue, 1 Dec 2026")
    for day, due in (("Wed, 2 Dec 2026", "22"), ("Thu, 3 Dec 2026", "23")):
        (task,) = api.mail(f"Nộp đơn | Hạn {due}/12/2026 | {extra}", day)
        assert task["due"] == f"2026-12-{due}"
        assert (task["audience"], task["decision"]["label"]) == (["K24"], "NOT_APPLIES")
        assert evidence(task, "AUDIENCE") == ["K24"]
        (basis,) = task["basis"]
        assert basis["text"].startswith("Nộp đơn | K24")


def test_follow_up_mail_keeps_the_condition(api):
    api.mail("Nộp đơn | Hạn 18/12/2026 | Nếu đủ tín chỉ", "Tue, 1 Dec 2026")
    (task,) = api.mail("Nộp đơn | Hạn 22/12/2026 | Nộp qua cổng", "Wed, 2 Dec 2026")
    assert task["conditions"] == ["Nếu đủ tín chỉ"]
    assert task["channel"] == ["Nộp qua cổng"]


@pytest.mark.parametrize("text", ["Nộp đơn | K24 | Nếu đủ tín chỉ", "Nộp đơn | Nếu đủ tín chỉ"])
def test_a_student_can_refuse_mail_that_applies_by_default(api, text):
    (task,) = api.mail(text + " | Hạn 18/12/2026", "Tue, 1 Dec 2026")
    assert (task["decision"]["provider"], task["question"]) == ("mail-recipient", None)
    refused = api.answer(task, "applies", "no")
    assert (refused["decision"]["label"], refused["decision"]["provider"]) == (
        "NOT_APPLIES",
        "student",
    )
    (revised,) = api.mail(text + " | Hạn 22/12/2026", "Wed, 2 Dec 2026")
    assert (revised["due"], revised["decision"]["label"]) == ("2026-12-22", "NOT_APPLIES")
    again = api.answer(revised, "applies", "unsure")
    assert again["decision"] == task["decision"]
    assert again["prediction"] == task["prediction"]


@pytest.mark.parametrize("scores", [(0.98, 0.01, 0.01), (0.01, 0.98, 0.01)])
def test_mail_that_the_model_decides_takes_no_answer(open_api, scores):
    api = open_api(fixed(*scores))
    (task,) = api.mail("Nộp đơn | K24", "Tue, 1 Dec 2026")
    assert api.try_answer(task, "applies", "no").status_code == 409


@pytest.mark.parametrize("last", ["Hạn 28/12/2026 | Moodle", "Hạn 30/12/2026"])
def test_third_mail_keeps_the_condition_the_second_one_added(api, last):
    api.mail("Nộp đơn | K24 | Hạn 28/12/2026", "Tue, 1 Dec 2026")
    api.mail("Nộp đơn | Hạn 28/12/2026 | Nếu GPA từ 3.0", "Wed, 2 Dec 2026")
    (third,) = api.mail(f"Nộp đơn | {last}", "Thu, 3 Dec 2026")
    assert evidence(third, "AUDIENCE") == third["audience"] == ["K24"]
    assert evidence(third, "CONDITION") == third["conditions"] == ["Nếu GPA từ 3.0"]


def test_new_condition_replaces_the_kept_one(api):
    api.mail("Nộp đơn | K24 | Hạn 28/12/2026 | Nếu GPA từ 3.0", "Tue, 1 Dec 2026")
    (task,) = api.mail("Nộp đơn | Hạn 28/12/2026 | Nếu đủ tín chỉ", "Wed, 2 Dec 2026")
    assert evidence(task, "AUDIENCE") == ["K24"]
    assert evidence(task, "CONDITION") == task["conditions"] == ["Nếu đủ tín chỉ"]


def test_kept_study_year_uses_the_date_of_its_own_notice(open_api):
    dates = []

    def scores(row):
        dates.append(str(row["reference_date"]))
        return 0.1, 0.1, 0.8

    api = open_api(LightGBMAdapter(scores))
    api.post("Nộp đơn | Sinh viên năm thứ hai", day="2026-06-15")
    api.post("Nộp đơn | Hạn 28/12/2026", day="2026-12-14")
    (task,) = api.post("Nộp đơn | Hạn 30/12/2026", day="2026-12-15")
    assert task["reference_date"] == "2026-12-15"
    api.post("Nộp đơn | Sinh viên năm thứ hai", day="2026-12-16")
    assert dates == ["2026-06-15"] * 3 + ["2026-12-16"]


@pytest.mark.parametrize("last", ["Hạn 28/12/2026 | Moodle", "Hạn 30/12/2026"])
def test_merge_keeps_the_evidence_of_the_folded_audience(api, last):
    (web,) = api.post("Nộp đơn | K25 | Hạn 18/12/2026")
    api.mail("Nộp đơn | K24 | Hạn 28/12/2026", "Tue, 1 Dec 2026")
    events = api.mail(f"Nộp đơn | {last}", "Wed, 2 Dec 2026")
    mail = next(e for e in events if e["source"] == "email")
    body = {"version": mail["version"], "into": web["id"]}
    (merged,) = api.full(api.send("POST", f"/v1/events/{mail['id']}/merge", body))["events"]
    assert evidence(merged, "AUDIENCE") == merged["audience"] == ["K24"]


GPA = "Nộp đơn | K24 | Hạn 28/12/2026 | Nếu GPA từ 3.0"


def refused_web_task(open_api):
    """Return a session for a K24 student who answered no to a web task with a condition."""
    api = open_api(demo_decision)
    api.send("PUT", "/v1/profile", {"cohort": 2024})
    (web,) = api.post(GPA)
    return api, api.answer(web, "applies", "no")


def check_refusal(task):
    assert evidence(task, "AUDIENCE") == task["audience"] == ["K24"]
    assert evidence(task, "CONDITION") == task["conditions"] == ["Nếu GPA từ 3.0"]
    assert (task["confirmation"], task["decision"]["label"]) == ("no", "NOT_APPLIES")


def merge(api, folded, target):
    body = {"version": folded["version"], "into": target["id"]}
    response = api.send("POST", f"/v1/events/{folded['id']}/merge", body)
    return next(e for e in api.full(response)["events"] if e["id"] == target["id"])


@pytest.mark.parametrize("last", ["Hạn 30/12/2026", "K24 | Hạn 30/12/2026"])
def test_merged_mail_with_the_same_audience_keeps_the_condition(open_api, last):
    api, web = refused_web_task(open_api)
    api.mail("Nộp đơn | K24 | Hạn 28/12/2026", "Tue, 1 Dec 2026")
    events = api.mail(f"Nộp đơn | {last}", "Wed, 2 Dec 2026")
    merged = merge(api, next(e for e in events if e["source"] == "email"), web)
    assert merged["due"] == "2026-12-30"
    check_refusal(merged)


def test_merged_page_with_the_same_audience_keeps_the_condition(open_api):
    api, web = refused_web_task(open_api)
    events = api.post("Nộp đơn | K24 | Hạn 30/12/2026", "office")
    check_refusal(merge(api, next(e for e in events if e["stream"] == "office"), web))
    # The office page never gave the condition, so its next version does not remove it.
    (task,) = api.post("Nộp đơn | K24 | Hạn 31/12/2026", "office")
    assert task["due"] == "2026-12-31"
    check_refusal(task)


def test_page_can_remove_its_own_condition_after_a_merge(open_api):
    api, web = refused_web_task(open_api)
    events = api.mail("Nộp đơn | K24 | Hạn 28/12/2026", "Tue, 1 Dec 2026")
    check_refusal(merge(api, next(e for e in events if e["source"] == "email"), web))
    (task,) = api.post("Nộp đơn | K24 | Hạn 31/12/2026")
    assert (task["conditions"], task["basis"], task["confirmation"]) == ([], [], None)
    assert task["decision"]["label"] == "APPLIES"


def test_folded_page_can_remove_its_own_condition(open_api):
    api = open_api(demo_decision)
    api.send("PUT", "/v1/profile", {"cohort": 2024})
    (target,) = api.post("Nộp đơn | K24 | Hạn 28/12/2026", "office")
    folded = next(e for e in api.post(GPA) if e["stream"] == "course")
    api.answer(merge(api, folded, target), "applies", "no")
    (task,) = api.post("Nộp đơn | K24 | Hạn 30/12/2026", "office")
    check_refusal(task)
    (task,) = api.post("Nộp đơn | K24 | Hạn 31/12/2026")
    assert (task["conditions"], task["confirmation"]) == ([], None)


def test_page_keeps_the_condition_that_a_merged_mail_gave(open_api):
    api = open_api(demo_decision)
    api.send("PUT", "/v1/profile", {"cohort": 2024})
    (web,) = api.post("Nộp đơn | K24 | Hạn 28/12/2026")
    events = api.mail(GPA, "Tue, 1 Dec 2026")
    merge(api, next(e for e in events if e["source"] == "email"), web)
    (task,) = api.post("Nộp đơn | K24 | Hạn 31/12/2026")
    assert task["decision"]["label"] == "UNCLEAR"
    api.answer(task, "applies", "no")
    (task,) = api.post("Nộp đơn | K24 | Hạn 30/12/2026")
    check_refusal(task)


@pytest.mark.parametrize("follow_up", [None, "Nộp đơn | Hạn 29/12/2026"])
def test_page_in_an_older_workspace_can_remove_its_own_condition(follow_up):
    def page(text, stream="course"):
        tracker.replay(WebInput(kind="web", stream=stream, text=text))

    tracker = Timeline(demo_decision, profile=Student(cohort=2024))
    page(GPA)
    if follow_up:
        page(follow_up)
    old = tracker.snapshot().model_dump(mode="json")
    (saved,) = old["events"]
    saved.pop("notice_stream", None)
    for notice in saved["basis"]:
        notice.pop("stream", None)
    tracker = Timeline.restore(Snapshot.model_validate(old), demo_decision)
    page("Nộp đơn | K24 | Hạn 30/12/2026", "office")
    folded = next(t for t in tracker.events.values() if t.stream == "office")
    tracker.merge(folded.id, Merge(version=folded.version, into=saved["id"]))
    assert tracker.events[saved["id"]].conditions == ["Nếu GPA từ 3.0"]
    page("Nộp đơn | K24 | Hạn 31/12/2026")
    assert tracker.events[saved["id"]].conditions == []


def test_merged_mail_with_another_audience_drops_the_condition(open_api):
    api, web = refused_web_task(open_api)
    events = api.mail("Nộp đơn | K25 | Hạn 30/12/2026", "Wed, 2 Dec 2026")
    merged = merge(api, next(e for e in events if e["source"] == "email"), web)
    assert (merged["audience"], merged["conditions"]) == (["K25"], [])
    assert merged["confirmation"] is None


def test_mail_that_repeats_the_audience_keeps_the_condition(api):
    api.mail(GPA, "Tue, 1 Dec 2026")
    (task,) = api.mail("Nộp đơn | K24 | Hạn 30/12/2026", "Wed, 2 Dec 2026")
    assert task["due"] == "2026-12-30"
    assert evidence(task, "AUDIENCE") == task["audience"] == ["K24"]
    assert evidence(task, "CONDITION") == task["conditions"] == ["Nếu GPA từ 3.0"]
    (task,) = api.mail("Nộp đơn | K25 | Hạn 30/12/2026", "Thu, 3 Dec 2026")
    assert task["conditions"] == []


def test_page_revision_can_remove_the_condition(api):
    api.post(GPA)
    (task,) = api.post("Nộp đơn | K24 | Hạn 28/12/2026")
    assert (task["conditions"], task["basis"]) == ([], [])


@pytest.mark.parametrize("group", ["{} | Hạn 28/12/2026", "Lớp A | Hạn 28/12/2026 | Nếu là {}"])
@pytest.mark.parametrize(
    ("first", "second", "kept"),
    [
        ("2026-06-15", "2026-12-14", False),
        ("2026-12-14", "2027-01-11", True),
        ("2026-06-15", "2026-07-06", False),
        ("2026-07-06", "2026-07-07", True),
        ("2026-07-06", "2027-07-06", False),
    ],
)
def test_answer_ends_when_a_study_year_means_another_intake(api, group, first, second, kept):
    text = "Nộp đơn | " + group.format("sinh viên năm thứ hai")
    (task,) = api.post(text, day=first)
    api.answer(task, "applies", "yes")
    (task,) = api.post(text, day=second)
    assert task["confirmation"] == ("yes" if kept else None)


def test_answer_stays_while_a_kept_study_year_keeps_its_date(api):
    (task,) = api.post("Nộp đơn | Sinh viên năm thứ hai", day="2026-06-15")
    api.answer(task, "applies", "yes")
    (task,) = api.post("Nộp đơn | Hạn 28/12/2026", day="2026-12-14")
    assert task["confirmation"] == "yes"


def test_mail_merged_into_a_web_task_keeps_its_audience(open_api):
    api = open_api(fixed(0.01, 0.98, 0.01))
    (web,) = api.post("Nộp đơn | K24 | Hạn 18/12/2026")
    events = api.mail("Nộp đơn | Hạn 22/12/2026 | Nộp qua cổng", "Wed, 2 Dec 2026")
    mail = next(e for e in events if e["source"] == "email")
    body = {"version": mail["version"], "into": web["id"]}
    (merged,) = api.full(api.send("POST", f"/v1/events/{mail['id']}/merge", body))["events"]
    assert (merged["audience"], merged["channel"]) == (["K24"], ["Nộp qua cổng"])
    assert merged["decision"]["label"] == "NOT_APPLIES"


def test_web_revision_can_remove_the_audience(api):
    api.post("Nộp đơn | K24 | Hạn 18/12/2026")
    (task,) = api.post("Nộp đơn | Hạn 18/12/2026 | Nộp qua cổng")
    assert task["audience"] == []


def test_failed_rescoring_keeps_profile_answer_and_labels(open_api):
    def scores(row):
        if row["cohort"]:
            raise RuntimeError("synthetic failure")
        return 0.1, 0.1, 0.8

    api = open_api(LightGBMAdapter(scores))
    first, second = api.post("Nộp đơn | K24 | Hạn 18/12/2026\nGửi bài | K24 | Hạn 20/12/2026")
    api.answer(first, "applies", "yes")
    before = api.board()
    assert api.send("PUT", "/v1/profile", {"cohort": 2024}).status_code == 503
    assert api.try_answer(second, "cohort", 2024).status_code == 503
    assert api.board() == before


def test_confirmed_task_reaches_the_calendar(api):
    event, _ = api.post(MATH + "\nGửi bài | Sinh viên Khoa Toán | Hạn 20/12/2026")
    api.answer(event, "applies", "yes")
    tasks = [Task.model_validate(e) for e in api.board()["events"]]
    assert [t.id for t in subscribed(tasks)] == [event["id"]]


def test_profile_options_are_public():
    with TestClient(create_app()) as client:
        response = client.get("/v1/profile-options")
    assert response.status_code == 200
    options = response.json()
    assert set(options) == set(Student.model_fields) - {"cohort"}
    assert options["major"][-1] == {"value": "OTHER", "label": "Khác"}
