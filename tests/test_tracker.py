"""Exercise the public tracker contract with invented notices only."""

import base64
import json
from pathlib import Path

import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app import spaces
from smartnotice.app.api import create_app
from smartnotice.app.decisions import LightGBMAdapter

TEXT = "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo"


def _session(client, demo=False):
    response = client.post("/v1/demo", json={"empty": not demo})
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["token"]}


@pytest.fixture
def client():
    with TestClient(create_app()) as api:
        api.headers.update(_session(api))
        yield api


def _post(client, text=TEXT, stream="course"):
    response = client.post("/v1/notices", json={"stream": stream, "kind": "web", "text": text})
    return expand(client, response)


def test_web_revision_history_and_idempotency(client):
    first = _post(client)["events"][0]
    assert first["decision"]["label"] == "UNCLEAR"
    assert first["question"]["field"] == "cohort"
    assert first["due"] == "2026-12-18"
    assert len(_post(client)["changes"]) == 1
    second = _post(client, TEXT.replace("18/", "22/").replace("K24", "K25"))
    (event,) = second["events"]
    assert first["id"] == event["id"] and event["version"] == 2
    change = second["changes"][-1]
    assert change["before"]["due"] == "2026-12-18"
    assert change["after"]["due"] == "2026-12-22"
    assert change["after"]["audience"] == ["K25"]
    assert _post(client) == second
    assert client.get("/v1/changes?after=1").json() == [change]
    assert len(_post(client, stream="another")["events"]) == 2
    assert (
        client.post(
            f"/v1/events/{first['id']}/answer",
            json={"version": 1, "field": "cohort", "value": 2024},
        ).status_code
        == 409
    )


def test_only_changed_actions_get_new_versions(client):
    source = TEXT + "\nNộp bài | K24 | Hạn 29/12/2026"
    first = _post(client, source)
    other = first["events"][1]
    edited = expand(
        client, client.patch("/v1/events/" + other["id"], json={"version": 1, "due": "2026-12-30"})
    )["events"][1]
    latest = _post(client, source.replace("18/", "22/"))
    assert latest["events"][1] == edited
    assert len(latest["changes"]) == 4
    assert latest["changes"][-1]["before"]["doc_id"] == first["events"][0]["doc_id"]


def test_bad_inputs_do_not_mutate_the_timeline_or_echo_text(client):
    before = _post(client)
    for text, code in [("private@example.invalid", 422), (TEXT + "\n" + TEXT, 409)]:
        response = client.post(
            "/v1/notices", json={"stream": "course", "kind": "web", "text": text}
        )
        assert response.status_code == code
        assert text not in response.text
    assert expand(client, client.get("/v1/timeline")) == before


def test_expired_session_cannot_be_revived(client, monkeypatch):
    now = spaces.monotonic()
    monkeypatch.setattr(spaces, "monotonic", lambda: now + spaces.IDLE_SECONDS + 1)
    assert client.get("/v1/timeline").status_code == 401


def test_lightgbm_abstention_can_survive_an_answer():
    with TestClient(create_app(predict=LightGBMAdapter(lambda row: [0.2, 0.2, 0.6]))) as api:
        api.headers.update(_session(api))
        event = _post(api)["events"][0]
        after = expand(
            api,
            api.post(
                f"/v1/events/{event['id']}/answer",
                json={"version": 1, "field": "cohort", "value": 2024},
            ),
        )["events"][0]
        assert after["decision"]["label"] == "UNCLEAR"
        assert after["question"]["field"] == "applies"
    with pytest.raises(ValueError):
        LightGBMAdapter(lambda row: [0.1, 0.2, 0.3])({})


def test_follow_up_rescores_session_and_preserves_uncertainty(client):
    board = _post(
        client, TEXT + "\nNộp hồ sơ | K23 | Hạn 10/12/2026\nGửi bài | K24 | Nếu đủ tín chỉ"
    )
    assert [row["due"] for row in board["events"]] == ["2026-12-10", "2026-12-18", None]
    event = board["events"][1]
    url = f"/v1/events/{event['id']}/answer"
    assert client.post(url, json={"version": 1, "field": "cohort", "value": 24}).status_code == 422
    answer = {"version": 1, "field": "cohort", "value": 2024}
    result = expand(client, client.post(url, json=answer))
    assert [e["decision"]["label"] for e in result["events"]] == [
        "NOT_APPLIES",
        "APPLIES",
        "UNCLEAR",
    ]
    assert [e["question"] and e["question"]["field"] for e in result["events"]] == [
        None,
        None,
        "applies",
    ]
    assert client.post(url, json=answer).status_code == 409
    assert expand(client, client.put("/v1/profile", json={}))["events"][1]["question"]


def test_injected_lightgbm_is_called_again_without_silver_features():
    calls = []

    def score(row):
        calls.append(row)
        return [0.91, 0.04, 0.05] if row["cohort"] else [0.01, 0.01, 0.98]

    with TestClient(create_app(predict=LightGBMAdapter(score))) as api:
        api.headers.update(_session(api))
        event = _post(api)["events"][0]
        assert event["decision"]["confidence"] == 0.98
        after = expand(
            api,
            api.post(
                f"/v1/events/{event['id']}/answer",
                json={"version": 1, "field": "cohort", "value": 2024},
            ),
        )["events"][0]
        assert after["decision"]["label"] == "APPLIES"
        assert [row["cohort"] for row in calls] == [None, 2024]
        assert calls[1]["audience_texts"] == ["K24"]
        assert not {"constraints", "rule_reason", "label"} & calls[1].keys()


def test_manual_edits_and_cancellation_are_auditable(client):
    event = _post(client)["events"][0]
    url = "/v1/events/" + event["id"]
    edit = {"version": 1, "due": "2026-12-20", "status": "done"}
    updated = expand(client, client.patch(url, json=edit))
    assert updated["events"][0]["status"] == "done"
    assert updated["changes"][-1]["kind"] == "edited"
    assert client.patch(url, json=edit).status_code == 409
    assert client.patch(url, json={"version": 2, "status": "cancelled"}).status_code == 200
    current = _post(client, TEXT.replace("18/", "22/"))["events"][0]
    assert current["status"] == "cancelled"
    assert current["due"] == "2026-12-22"


def test_email_requires_consent_and_uses_header_year(client):
    raw = (
        "Date: Tue, 1 Dec 2026 10:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8"
        "\r\n\r\nGửi bài | K24 | Hạn 18/12 | private@example.invalid"
    )
    payload = {"kind": "email", "stream": "mail", "eml": base64.b64encode(raw.encode()).decode()}
    assert client.post("/v1/notices", json=payload).status_code == 422
    response = client.post("/v1/notices", json=payload | {"consent_ref": "synthetic"})
    board = expand(client, response)
    assert "example.invalid" not in json.dumps(board)
    (event,) = board["events"]
    assert event["due"] == "2026-12-18" and event["inferred"]
    for span in event["spans"]:
        assert event["text"][span["start"] : span["end"]] == span["text"]


def test_sessions_are_private_and_deletable(client):
    _post(client)
    other = _session(client)
    assert not expand(client, client.get("/v1/timeline", headers=other), headers=other)["events"]
    assert client.delete("/v1/demo").status_code == 204
    assert client.get("/v1/timeline").status_code == 401
    assert client.get("/v1/timeline", headers=other).status_code == 200


def test_demo_web_and_mail_feeds_finish_without_duplicates(client):
    client.headers.update(_session(client, True))
    initial = expand(client, client.get("/v1/timeline"))
    assert {e["source"] for e in initial["events"]} == {"web", "email"}
    for source in ("web", "email"):
        url = f"/v1/watchers/{source}/poll"
        result = expand(client, client.post(url))
        assert result["changes"][-1]["kind"] == "revised"
        while source in result["pending_feeds"]:
            result = expand(client, client.post(url))
        assert expand(client, client.post(url)) == result
    # The last mail arrives in a new thread and waits as a suggested merge.
    assert len(result["events"]) == len(initial["events"]) + 1


def test_openapi_matches_export_and_static_assets(client):
    contract = Path("docs/openapi.json")
    assert client.get("/openapi.json").json() == json.loads(contract.read_text(encoding="utf-8"))
    assert "SmartNotice" in client.get("/").text
    assert client.get("/app.js").status_code == 200


def test_space_opt_in(client, monkeypatch):
    import httpx
    from smartnotice.app import bamibert

    text = "Nộp hồ sơ ngày 25/12."
    start = text.index("25")
    event = {
        "action": {"text": "Nộp hồ sơ", "start": 0, "end": 9, "label": "ACTION"},
        "arguments": [
            {
                "text": "25/12",
                "start": start,
                "end": start + 5,
                "label": "TIME",
                "role": "DEADLINE",
                "date": "2026-12-25",
                "inferred_year": True,
            }
        ],
    }
    calls = []

    def serve(request):
        calls.append(request.method)
        assert request.headers["Authorization"] == "Bearer fake"
        if request.method == "POST":
            assert json.loads(request.content) == {"data": [text, "2026-12-01"]}
            return httpx.Response(200, json={"event_id": "abc"})
        return httpx.Response(
            200,
            text="event: heartbeat\n\nevent: complete\ndata: "
            + json.dumps([{"events": [event]}])
            + "\n\n",
        )

    data = dict(
        kind="web", stream="test", text=text, reference_date="2026-12-01", use_bamibert=True
    )
    monkeypatch.delenv("SMARTNOTICE_HF_TOKEN", raising=False)
    assert client.get("/v1/timeline").json()["bamibert_available"] is False
    missing = client.post("/v1/notices", json=data)
    assert missing.status_code == 503 and "not configured" in missing.json()["detail"]
    constructor = httpx.Client
    monkeypatch.setattr(
        bamibert.httpx,
        "Client",
        lambda **kw: constructor(transport=httpx.MockTransport(serve), **kw),
    )
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    assert client.get("/v1/timeline").json()["bamibert_available"] is True
    assert client.post("/v1/notices", json=dict(data, use_bamibert=False)).status_code == 422
    assert not calls
    for _ in range(2):
        response = client.post("/v1/notices", json=data)
        task = expand(client, response)["events"][0]
        assert task["due"] == "2026-12-25" and task["inferred"]
        assert task["extractor"] == "bamibert-space"
    assert calls == ["POST", "GET"]
    event["action"]["end"] = 2
    assert client.post("/v1/notices", json=dict(data, stream="other")).status_code == 502
    assert len(client.get("/v1/timeline").json()["events"]) == 1


def test_bamibert_replay_is_separate_from_demo(client, monkeypatch):
    from smartnotice.app import api
    from smartnotice.app.extraction import extract_demo

    calls = []

    def remote(notice):
        calls.append(notice.doc_id)
        return extract_demo(notice).model_copy(update={"annotator_id": "bamibert-space"})

    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    monkeypatch.setattr(api, "extract_bamibert", remote)
    data = dict(kind="web", stream="course", text=TEXT)
    for enabled in (False, True, True):
        response = client.post("/v1/notices", json=dict(data, use_bamibert=enabled))
        assert response.status_code == 200
    assert len(calls) == 1


def test_bamibert_rejects_oversized_text_and_mail(client, monkeypatch):
    from smartnotice.app import bamibert

    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    monkeypatch.setattr(bamibert.httpx, "Client", lambda **kw: pytest.fail("unexpected request"))
    mail = dict(
        kind="email",
        stream="test",
        eml=base64.b64encode(b"Subject: demo\r\n\r\n" + b"a" * 12001).decode(),
        consent_ref="synthetic",
    )
    web = dict(kind="web", stream="test", text="a" * 12001)
    for data in (mail, web):
        assert client.post("/v1/notices", json=dict(data, use_bamibert=True)).status_code == 422


@pytest.fixture
def remote_import(client, monkeypatch):
    from smartnotice.app import bamibert

    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")

    def submit(text, rows, role="DEADLINE", stream="course", reference_date=None):
        def span(value, label, offset=0):
            i = text.index(value, offset)
            return dict(start=i, end=i + len(value), label=label, text=value)

        events = []
        pos = 0
        for action, dates in rows:
            anchor = span(action, "ACTION", pos)
            pos = anchor["end"]
            args = []
            for value, day in dates:
                evidence = span(value, "TIME", pos)
                pos = evidence["end"]
                args.append(dict(**evidence, role=role, date=day, inferred_year=False))
            events.append(dict(action=anchor, arguments=args))
        monkeypatch.setattr(bamibert, "_request", lambda *_: {"events": events})
        result = client.post(
            "/v1/notices",
            json=dict(
                kind="web",
                stream=stream,
                text=text,
                use_bamibert=True,
                reference_date=reference_date,
            ),
        )
        assert result.status_code == 200, result.text
        return expand(client, result)

    return submit


def test_penalty_does_not_cancel_remote_task(remote_import):
    text = "Sinh viên nộp học phí trước ngày 25/12/2026, quá hạn sẽ bị hủy kết quả đăng ký."
    task = remote_import(text, [("nộp học phí", [("25/12/2026", "2026-12-25")])])["events"][0]
    assert (
        task["source_status"] == "unknown" and task["status_review"] and task["due"] == "2026-12-25"
    )


def test_switch_preserves_edit_and_allows_switch_back(client, remote_import):
    task = _post(client)["events"][0]
    assert (
        client.patch(
            "/v1/events/" + task["id"], json={"version": 1, "due": "2026-12-24"}
        ).status_code
        == 200
    )
    remote = remote_import(TEXT, [("Đăng ký học phần", [])])
    local = _post(client)
    for board in (remote, local):
        assert board["events"][0]["due"] == "2026-12-24"
        assert board["events"][0]["edited"] == ["due"]
        assert not board["changes"][-1]["alerts"]
        assert board["changes"][-1]["kind"] == "reextracted"
    assert local["events"][0]["extractor"] == task["extractor"]


@pytest.mark.parametrize("repeat_action", [False, True])
def test_ambiguous_remote_tasks_keep_other_events(remote_import, repeat_action):
    dates = [("20/12/2026", "2026-12-20"), ("25/12/2026", "2026-12-25")]
    text = (
        "Nộp hồ sơ trước 20/12/2026, "
        + ("Nộp hồ sơ " if repeat_action else "")
        + "bản giấy trước 25/12/2026. Đăng ký ngay."
    )
    rows = (
        [("Nộp hồ sơ", dates[:1]), ("Nộp hồ sơ", dates[1:])]
        if repeat_action
        else [("Nộp hồ sơ", dates)]
    )
    board = remote_import(text, rows + [("Đăng ký", [])])
    tasks = {t["action"]: t for t in board["events"]}
    assert tasks["Nộp hồ sơ"]["due"] is None
    assert tasks["Nộp hồ sơ"]["extraction_review"]
    assert not tasks["Đăng ký"]["extraction_review"]
    assert len(tasks["Nộp hồ sơ"]["arguments"]) == 2


def test_remote_cancellation_keeps_previous_status_and_date(client, remote_import):
    _post(client, "Đăng ký hội thảo | K24 | Hạn 20/12/2026")
    text = "Đăng ký hội thảo | Hủy"
    _post(client, text)
    for board in (
        remote_import(text, [("Đăng ký hội thảo", [])]),
        _post(client, text),
        remote_import(
            "Trường thông báo việc đăng ký hội thảo đã bị hủy.", [("đăng ký hội thảo", [])]
        ),
    ):
        task = board["events"][0]
        assert task["source_status"] == "cancelled" and task["due"] == "2026-12-20"
        assert not board["changes"][-1]["alerts"]
    assert task["status_review"]


def test_remote_switch_after_reschedule(client, remote_import):
    _post(client, "Đăng ký hội thảo | K24 | Hạn 20/12/2026")
    text = "Đăng ký hội thảo | Dời sang 27/12/2026"
    _post(client, text)
    remote = remote_import(
        text, [("Đăng ký hội thảo", [("27/12/2026", "2026-12-27")])], "EVENT_TIME"
    )
    for board in (remote, _post(client, text)):
        task = board["events"][0]
        assert task["audience"] == ["K24"]
        assert task["due"] == "2026-12-27" and not task["event_date"]
        assert board["changes"][-1]["kind"] == "reextracted"


@pytest.mark.parametrize("second", ["Nộp hồ sơ. ", "Nộp hồ sơ trước 25/12/2026. "])
def test_remote_consistent_dates(remote_import, second):
    dates = [("25/12/2026", "2026-12-25")]
    rows = [("Nộp hồ sơ", dates if "25" in second else []), ("Nộp hồ sơ", dates)]
    task = remote_import(second + "Nộp hồ sơ trước 25/12/2026.", rows)["events"][0]
    assert task["due"] == "2026-12-25" and not task["extraction_review"]


def test_remote_prose_preserves_role(client, remote_import):
    _post(client, "Đăng ký hội thảo | K24 | Hạn 20/12/2026")
    text = "Lớp học tạm dừng tuần này, sinh viên đăng ký hội thảo diễn ra ngày 27/12/2026."
    task = remote_import(
        text, [("đăng ký hội thảo", [("27/12/2026", "2026-12-27")])], "EVENT_TIME"
    )["events"][0]
    assert task["event_date"] == "2026-12-27" and task["due"] != "2026-12-27"


def test_remote_conflict_preserves_correction_until_confirmed(client, remote_import):
    task = _post(client, "Nộp hồ sơ | K24 | Hạn 20/12/2026")["events"][0]
    url = "/v1/events/" + task["id"]
    assert client.patch(url, json=dict(version=1, due="2026-12-18")).status_code == 200
    dates = [("20/12/2026", "2026-12-20"), ("25/12/2026", "2026-12-25")]
    board = remote_import("Nộp hồ sơ trước 20/12/2026 hoặc 25/12/2026.", [("Nộp hồ sơ", dates)])
    task = board["events"][0]
    assert task["due"] == "2026-12-18" and task["extraction_review"]
    assert not board["changes"][-1]["alerts"]
    confirmed = expand(
        client, client.patch(url, json=dict(version=task["version"], due="2026-12-18"))
    )
    assert not confirmed["events"][0]["extraction_review"]


def test_identical_deadlines_in_one_remote_action(client, remote_import):
    text = "Nộp hồ sơ trước 25/12/2026, hạn cuối 25/12/2026."
    task = remote_import(text, [("Nộp hồ sơ", [("25/12/2026", "2026-12-25")] * 2)])["events"][0]
    assert task["due"] == "2026-12-25" and not task["extraction_review"]
    assert "STATUS:TENTATIVE" in client.get("/v1/events/" + task["id"] + "/calendar").text


def test_review_superseded_notice_cannot_roll_back(client, remote_import):
    first = "Nộp hồ sơ | K24 | Hạn 20/12/2026"
    _post(client, first)
    latest = _post(client, first.replace("20/", "27/"))
    assert remote_import(first, [("Nộp hồ sơ", [("20/12/2026", "2026-12-20")])]) == latest


@pytest.mark.parametrize("cancelled", [True, False])
def test_review_remote_missing_date(remote_import, cancelled):
    remote_import("Nộp hồ sơ trước 20/12/2026.", [("Nộp hồ sơ", [("20/12/2026", "2026-12-20")])])
    text = "Nộp hồ sơ đã bị hủy." if cancelled else "Nộp hồ sơ theo hướng dẫn."
    board = remote_import(text, [("Nộp hồ sơ", [])])
    if cancelled:
        assert board["events"][0]["due"] == "2026-12-20"
        assert board["events"][0]["status_review"]
    else:
        assert "removed" in board["changes"][-1]["alerts"]


@pytest.mark.parametrize("field,alert", [("Hủy", "cancelled"), ("Hạn 25/12/2026", "date_added")])
def test_review_extractor_switch_reports_changes(client, remote_import, field, alert):
    text = "Đăng ký hội thảo | " + field
    remote_import(text, [("Đăng ký hội thảo", [])])
    board = _post(client, text)
    assert alert in board["changes"][-1]["alerts"]
    assert alert in board["events"][0]["attention"]


def test_review_postponed_new_date_needs_check(client, remote_import):
    _post(client, "Đăng ký hội thảo | Tạm hoãn")
    board = remote_import(
        "Đăng ký hội thảo ngày 27/12/2026.",
        [("Đăng ký hội thảo", [("27/12/2026", "2026-12-27")])],
        "EVENT_TIME",
    )
    task = board["events"][0]
    assert task["source_status"] == "postponed" and task["status_review"]
    assert "resumed" not in board["changes"][-1]["alerts"]


def test_review_ack_status_explicitly(client, remote_import):
    task = remote_import("Nộp hồ sơ, quá hạn sẽ bị hủy.", [("Nộp hồ sơ", [])])["events"][0]
    path = "/v1/events/" + task["id"] + "/seen"
    assert expand(client, client.post(path, json={"version": 1}))["events"][0]["status_review"]
    result = client.post(path, json={"version": 1, "confirm_status_review": True})
    assert result.status_code == 200 and not expand(client, result)["events"][0]["status_review"]


@pytest.mark.parametrize("cancelled", [True, False])
def test_review_merge_remote_source(client, remote_import, cancelled):
    target = _post(client, "Nộp hồ sơ | Hạn 25/12/2026", stream="other")["events"][0]
    text = "Nộp hồ sơ | " + ("Hủy" if cancelled else "Hạn 20/12/2026")
    source = next(e for e in _post(client, text)["events"] if e["stream"] == "course")
    if cancelled:
        board = remote_import(text, [("Nộp hồ sơ", [])])
    else:
        assert (
            client.patch(
                "/v1/events/" + source["id"], json=dict(version=1, due="2026-12-18")
            ).status_code
            == 200
        )
        board = remote_import(
            "Nộp hồ sơ trước 20/12/2026 hoặc 25/12/2026.",
            [("Nộp hồ sơ", [("20/12/2026", "2026-12-20"), ("25/12/2026", "2026-12-25")])],
        )
    current = next(e for e in board["events"] if e["id"] == source["id"])
    result = client.post(
        "/v1/events/" + source["id"] + "/merge",
        json=dict(into=target["id"], version=current["version"]),
    )
    assert result.status_code == 200, result.text
    task = expand(client, result)["events"][0]
    if cancelled:
        assert task["source_status"] == "cancelled" and "cancelled" in task["attention"]
    else:
        assert task["due"] == "2026-12-18" and "due" in task["edited"]


def test_switch_adds_new_action_without_rolling_back_other_tasks(client, remote_import):
    text = "Đăng ký hội thảo | Hạn 20/12/2026 | Sinh viên nộp học phí trước 25/12/2026"
    _post(client, text)
    rows = [
        ("Đăng ký hội thảo", [("20/12/2026", "2026-12-20")]),
        ("nộp học phí", [("25/12/2026", "2026-12-25")]),
    ]
    board = remote_import(text, rows)
    assert {t["action"]: t["due"] for t in board["events"]} == {
        "Đăng ký hội thảo": "2026-12-20",
        "nộp học phí": "2026-12-25",
    }
    assert remote_import(text, rows) == board
    _post(client, "Đăng ký hội thảo | Hạn 27/12/2026")
    replay = _post(client, text)
    assert (
        next(t for t in replay["events"] if t["action"] == "Đăng ký hội thảo")["due"]
        == "2026-12-27"
    )


@pytest.mark.parametrize("local_first", [True, False])
def test_switch_matches_nested_action_in_either_direction(client, remote_import, local_first):
    text = "Đăng ký hội thảo | Hạn 20/12/2026"

    def local():
        return _post(client, text)

    def remote():
        return remote_import(text, [("Đăng ký", [])])

    first, second = (local, remote) if local_first else (remote, local)
    original = first()["events"][0]
    updated = second()
    (task,) = updated["events"]
    assert task["id"] == original["id"]
    assert task["extractor"] != original["extractor"]
    assert updated["changes"][-1]["kind"] == "reextracted"


def test_pending_reviews_survive_neutral_update_and_clear_independently(client, remote_import):
    action = "Nộp hồ sơ"
    dates = [("20/12/2026", "2026-12-20"), ("25/12/2026", "2026-12-25")]
    remote_import("Nộp hồ sơ đã bị hủy.", [(action, [])])
    remote_import("Nộp hồ sơ trước 20/12/2026 hoặc 25/12/2026.", [(action, dates)])
    task = remote_import("Nộp hồ sơ theo hướng dẫn.", [(action, [])])["events"][0]
    assert task["status_review"] and task["review_dates"] == ["due"] and task["extraction_review"]
    task = remote_import("Nộp hồ sơ trước 25/12/2026.", [(action, dates[1:])])["events"][0]
    assert task["status_review"] and not task["extraction_review"] and task["due"] == "2026-12-25"
    result = client.post(
        "/v1/events/" + task["id"] + "/seen",
        json=dict(version=task["version"], confirm_status_review=True),
    )
    assert not expand(client, result)["events"][0]["status_review"]


def test_conflicting_dates_after_pause_keep_status_check(client, remote_import):
    _post(client, "Đăng ký hội thảo | Tạm hoãn")
    dates = [("27/12/2026", "2026-12-27"), ("28/12/2026", "2026-12-28")]
    task = remote_import(
        "Đăng ký hội thảo ngày 27/12/2026 hoặc 28/12/2026.",
        [("Đăng ký hội thảo", dates)],
        "EVENT_TIME",
    )["events"][0]
    assert task["status_review"] and task["extraction_review"]
    response = client.patch(
        "/v1/events/" + task["id"], json=dict(version=task["version"], event_date="2026-12-27")
    )
    confirmed = expand(client, response)["events"][0]
    assert confirmed["status_review"] and not confirmed["extraction_review"]


def test_removed_date_clears_added_alert(client, remote_import):
    text = "Đăng ký hội thảo | Hạn 20/12/2026"
    rows = [("Đăng ký hội thảo", [])]
    remote_import(text, rows)
    assert "date_added" in _post(client, text)["events"][0]["attention"]
    task = remote_import(text, rows)["events"][0]
    assert task["due"] is None and task["attention"] == ["removed"]


def test_carried_status_cannot_quote_previous_notice(client, remote_import):
    old = _post(client, "Đăng ký hội thảo | Tạm hoãn")["events"][0]
    assert old["status_text"]
    task = remote_import(
        "Đăng ký hội thảo ngày 27/12/2026.",
        [("Đăng ký hội thảo", [("27/12/2026", "2026-12-27")])],
        "EVENT_TIME",
    )["events"][0]
    assert task["source_status"] == "postponed" and task["status_text"] is None


def test_switch_keeps_separate_actions_when_overlap_is_ambiguous(client, remote_import):
    text = "Đăng ký và nộp hồ sơ | Hạn 20/12/2026"
    _post(client, text)
    board = remote_import(text, [("Đăng ký", []), ("nộp hồ sơ", [])])
    assert {t["action"] for t in board["events"]} == {
        "Đăng ký và nộp hồ sơ",
        "Đăng ký",
        "nộp hồ sơ",
    }


def test_acknowledged_status_stays_clear_after_neutral_notice(client, remote_import):
    rows = [("Nộp hồ sơ", [])]
    task = remote_import("Nộp hồ sơ đã bị hủy.", rows)["events"][0]
    response = client.post(
        "/v1/events/" + task["id"] + "/seen",
        json=dict(version=task["version"], confirm_status_review=True),
    )
    assert response.status_code == 200
    assert not remote_import("Nộp hồ sơ theo hướng dẫn.", rows)["events"][0]["status_review"]


@pytest.mark.parametrize("suffix", ["", "\nNộp bài | Hạn 28/12/2026"])
def test_switch_current_page_after_other_line_changes(client, remote_import, suffix):
    line = "Đăng ký hội thảo | Hạn 20/12/2026"
    first = line + "\nNộp bài | Hạn 29/12/2026"
    _post(client, first)
    current = _post(client, line + suffix)
    rows = [("Đăng ký hội thảo", [])]
    assert remote_import(first, rows) == current
    board = remote_import(line + suffix, rows)
    task = next(t for t in board["events"] if t["action"] == "Đăng ký hội thảo")
    assert task["extractor"] == "bamibert-space"
    assert task["due"] is None


def test_switch_nested_revision(client, remote_import):
    text = "Đăng ký hội thảo | Hạn 20/12/2026"
    original = remote_import(text, [("Đăng ký", [])])["events"][0]
    _post(client, text)
    (task,) = _post(client, text.replace("20/", "27/"))["events"]
    assert task["id"] == original["id"] and task["due"] == "2026-12-27"


def _conflicting_notice(remote_import):
    return remote_import(
        "Nộp hồ sơ trước 20/12/2026 hoặc 25/12/2026.",
        [("Nộp hồ sơ", [("20/12/2026", "2026-12-20"), ("25/12/2026", "2026-12-25")])],
    )


def test_merge_disputed_deadline_into_undated(client, remote_import):
    target = remote_import("Nộp hồ sơ.", [("Nộp hồ sơ", [])], stream="other")["events"][0]
    _post(client, "Nộp hồ sơ | Hạn 20/12/2026")
    source = next(
        t for t in _conflicting_notice(remote_import)["events"] if t["stream"] == "course"
    )
    result = client.post(
        "/v1/events/" + source["id"] + "/merge",
        json=dict(into=target["id"], version=source["version"]),
    )
    assert result.status_code == 200, result.text
    (task,) = expand(client, result)["events"]
    assert task["due"] == "2026-12-20" and task["review_dates"] == ["due"]


@pytest.mark.parametrize("calendar", [True, False])
def test_postponed_remote_date(client, remote_import, calendar):
    action = "Đăng ký hội thảo"
    _post(client, action + " | Tạm hoãn")
    task = remote_import(
        action + " ngày 27/12/2026.", [(action, [("27/12/2026", "2026-12-27")])], "EVENT_TIME"
    )["events"][0]
    if calendar:
        assert "STATUS:TENTATIVE" in client.get("/v1/events/" + task["id"] + "/calendar").text
    else:
        board = remote_import(action + " theo hướng dẫn.", [(action, [])])
        assert "removed" in board["changes"][-1]["alerts"]


def test_remote_action_named_cancel(remote_import):
    action = "Hủy học phần"
    task = remote_import(
        action + " trước ngày 20/12/2026.", [(action, [("20/12/2026", "2026-12-20")])]
    )["events"][0]
    assert not task["status_review"]
    board = remote_import(action + " theo hướng dẫn.", [(action, [])])
    assert "removed" in board["changes"][-1]["alerts"]


def test_notice_agrees_with_confirmation(client, remote_import):
    task = _conflicting_notice(remote_import)["events"][0]
    assert (
        client.patch(
            "/v1/events/" + task["id"], json=dict(version=task["version"], due="2026-12-25")
        ).status_code
        == 200
    )
    board = remote_import(
        "Nộp hồ sơ trước 25/12/2026.", [("Nộp hồ sơ", [("25/12/2026", "2026-12-25")])]
    )
    assert "edit_overridden" not in board["changes"][-1]["alerts"]


def test_switch_retains_corrected_baseline(client, remote_import):
    text = "Nộp hồ sơ | Hạn 20/12/2026"
    task = _post(client, text)["events"][0]
    assert (
        client.patch("/v1/events/" + task["id"], json=dict(version=1, due="2026-12-24")).status_code
        == 200
    )
    remote_import(text, [("Nộp hồ sơ", [])])
    task = _post(client, text + " | Moodle")["events"][0]
    assert task["due"] == "2026-12-24" and "edit_overridden" not in task["attention"]


def test_merge_cancellation_cue(client, remote_import):
    target = _post(client, "Nộp hồ sơ | Hạn 25/12/2026", "other")["events"][0]
    board = remote_import("Nộp hồ sơ đã bị hủy.", [("Nộp hồ sơ", [])])
    source = next(t for t in board["events"] if t["stream"] == "course")
    board = expand(
        client,
        client.post(
            "/v1/events/" + source["id"] + "/merge", json=dict(version=1, into=target["id"])
        ),
    )
    assert board["events"][0]["due"] == "2026-12-25"
    assert "removed" not in board["changes"][-1]["alerts"]


@pytest.mark.parametrize("older", [True, False])
def test_switch_after_independent_import(client, remote_import, older):
    text = "Nộp hồ sơ | Hạn 20/12/2026"
    if older:
        for day in (10, 9):
            result = client.post(
                "/v1/notices",
                json=dict(
                    kind="web",
                    stream="course",
                    text=text if day == 10 else text.replace("20/", "19/"),
                    reference_date=f"2026-12-{day:02}",
                ),
            )
            assert result.status_code == 200
        assert expand(client, result)["changes"][-1]["kind"] == "ignored"
    else:
        _post(client, text)
        _post(client, "Đăng ký hội thảo | Hạn 25/12/2026")
    board = remote_import(text, [("Nộp hồ sơ", [])], reference_date="2026-12-10" if older else None)
    assert board["changes"][-1]["kind"] == "reextracted"


@pytest.mark.parametrize("remote", [True, False])
def test_switch_wordings_become_distinct(client, remote_import, remote):
    text = "Đăng ký hội thảo | Hạn 20/12/2026"
    remote_import(text, [("Đăng ký", [])])
    _post(client, text)
    page = "Đăng ký | Hạn 22/12/2026\n" + text
    board = (
        remote_import(page, [("Đăng ký", []), ("Đăng ký hội thảo", [])])
        if remote
        else _post(client, page)
    )
    assert {t["action"] for t in board["events"]} == {"Đăng ký", "Đăng ký hội thảo"}
    assert len(_post(client, text.replace("20/", "27/"))["events"]) == 2


@pytest.mark.parametrize("conflict", [True, False])
def test_confirmed_review_unchanged_line(client, remote_import, conflict):
    dates = [("25/12/2026", "2026-12-25")]
    text = "Sinh viên nộp học phí trước ngày 25/12/2026"
    if conflict:
        dates.append(("27/12/2026", "2026-12-27"))
        text += " hoặc 27/12/2026."
    else:
        text += ", quá hạn sẽ bị hủy."
    rows = [("nộp học phí", dates)]
    task = remote_import(text, rows)["events"][0]
    url = "/v1/events/" + task["id"]
    if conflict:
        confirmed = expand(client, client.patch(url, json=dict(version=1, due="2026-12-25")))
    else:
        confirmed = expand(
            client, client.post(url + "/seen", json=dict(version=1, confirm_status_review=True))
        )
    assert remote_import(text + "\nLiên hệ phòng đào tạo.", rows) == confirmed


def test_status_confirmation_calendar_sequence(client, remote_import):
    _post(client, "Nộp hồ sơ | Hạn 25/12/2026")
    task = remote_import("Nộp hồ sơ đã bị hủy.", [("Nộp hồ sơ", [])])["events"][0]
    url = "/v1/events/" + task["id"]
    before = client.get(url + "/calendar").text
    assert "SEQUENCE:2" in before and "STATUS:TENTATIVE" in before
    board = expand(
        client, client.post(url + "/seen", json=dict(version=2, confirm_status_review=True))
    )
    after = client.get(url + "/calendar").text
    assert "SEQUENCE:3" in after and "STATUS:TENTATIVE" in after
    assert board["changes"][-1]["version"] == 3
    assert (
        expand(client, client.post(url + "/seen", json=dict(version=3, confirm_status_review=True)))
        == board
    )


def test_partial_switch_rejects_superseded_nested_action(client, remote_import):
    page = "Đăng ký hội thảo | Hạn 20/12/2026\nNộp bài | Hạn 29/12/2026"
    _post(client, page)
    _post(client, "Đăng ký hội thảo | Hạn 27/12/2026")
    board = remote_import(page, [("Đăng ký", [("20/12/2026", "2026-12-20")]), ("Nộp bài", [])])
    assert len(board["events"]) == 2
    assert {t["action"]: t["due"] for t in board["events"]} == {
        "Đăng ký hội thảo": "2026-12-27",
        "Nộp bài": None,
    }


def test_merge_acknowledged_cancellation(client, remote_import):
    target = _post(client, "Nộp hồ sơ | Hạn 25/12/2026", "other")["events"][0]
    board = remote_import("Nộp hồ sơ đã bị hủy.", [("Nộp hồ sơ", [])])
    source = next(t for t in board["events"] if t["stream"] == "course")
    url = "/v1/events/" + source["id"]
    assert (
        client.post(url + "/seen", json=dict(version=1, confirm_status_review=True)).status_code
        == 200
    )
    result = client.post(url + "/merge", json=dict(version=2, into=target["id"]))
    assert expand(client, result)["events"][0]["due"] == "2026-12-25"
    assert "removed" not in expand(client, result)["changes"][-1]["alerts"]


@pytest.mark.parametrize(
    ("status", "ical"),
    [("cancelled", "CANCELLED"), ("scheduled", "CONFIRMED"), ("postponed", "TENTATIVE")],
)
def test_verified_school_status(client, remote_import, status, ical):
    _post(client, "Nộp hồ sơ | Hạn 25/12/2026")
    task = remote_import("Nộp hồ sơ đã bị hủy.", [("Nộp hồ sơ", [])])["events"][0]
    url = "/v1/events/" + task["id"]
    result = client.post(
        url + "/seen", json=dict(version=2, confirm_status_review=True, verified_status=status)
    )
    assert result.status_code == 200, result.text
    change = expand(client, result)["changes"][-1]
    assert change["before"]["status_review"] and not change["after"]["status_review"]
    assert change["after"]["source_status"] == status
    assert "STATUS:" + ical in client.get(url + "/calendar").text


def test_unlinked_status_sentence(client, remote_import):
    action = "Đăng ký hội thảo"
    _post(client, action + " | Hạn 25/12/2026")
    rows = [(action, [("25/12/2026", "2026-12-25")])]
    text = action + " trước 25/12/2026."
    remote_import(text, rows)
    task = remote_import(text + "\nHội thảo đã bị hủy.", rows)["events"][0]
    assert task["status_review"] and task["cancellation_cue"]
    assert "STATUS:TENTATIVE" in client.get("/v1/events/" + task["id"] + "/calendar").text


def test_switch_back_skips_superseded_longer_action(client, remote_import):
    page = "Đăng ký hội thảo | Hạn 20/12/2026\nNộp bài | Hạn 29/12/2026"
    remote_import(page, [("Đăng ký", [("20/12/2026", "2026-12-20")]), ("Nộp bài", [])])
    remote_import("Đăng ký trước 27/12/2026.", [("Đăng ký", [("27/12/2026", "2026-12-27")])])
    board = _post(client, page)
    assert {t["action"]: t["due"] for t in board["events"]} == {
        "Đăng ký": "2026-12-27",
        "Nộp bài": "2026-12-29",
    }


def test_verified_resumption_after_cancellation(client, remote_import):
    _post(client, "Nộp hồ sơ | Hủy")
    task = remote_import(
        "Nộp hồ sơ trước 27/12/2026.", [("Nộp hồ sơ", [("27/12/2026", "2026-12-27")])]
    )["events"][0]
    assert task["source_status"] == "cancelled" and task["status_review"]
    url = "/v1/events/" + task["id"]
    board = expand(
        client,
        client.post(
            url + "/seen",
            json=dict(
                version=task["version"], confirm_status_review=True, verified_status="scheduled"
            ),
        ),
    )
    assert board["events"][0]["source_status"] == "scheduled"
    assert "STATUS:CONFIRMED" in client.get(url + "/calendar").text


def _dated_page(client, text, day=10, stream="course"):
    response = client.post(
        "/v1/notices",
        json=dict(kind="web", stream=stream, text=text, reference_date=f"2026-12-{day:02}"),
    )
    assert response.status_code == 200, response.text
    return expand(client, response)


@pytest.mark.parametrize("switch_first", [False, True])
def test_verified_status_survives_local_import(client, remote_import, switch_first):
    text = "Nộp hồ sơ | Hạn 25/12/2026\nHội thảo | Hủy"
    board = remote_import(text, [("Nộp hồ sơ", [("25/12/2026", "2026-12-25")])])
    if switch_first:
        board = _post(client, text)
    task = next(t for t in board["events"] if t["action"] == "Nộp hồ sơ")
    path = "/v1/events/" + task["id"]
    result = client.post(
        path + "/seen",
        json=dict(version=task["version"], confirm_status_review=True, verified_status="cancelled"),
    )
    assert expand(client, result)["events"][0]["source_status"] == "cancelled"
    updated = _post(client, text.replace("Hội thảo", "Hội nghị") if switch_first else text)
    task = next(t for t in updated["events"] if t["id"] == task["id"])
    assert task["source_status"] == "cancelled" and "resumed" not in task["attention"]
    assert "STATUS:CANCELLED" in client.get(path + "/calendar").text


def test_switch_discovers_newer_deadline_for_existing_task(client, remote_import):
    _dated_page(client, "Nộp học phí | Hạn 20/12/2026", 1)
    page = "Đăng ký hội thảo | Hạn 28/12/2026 | đồng thời nộp học phí trước 25/12/2026"
    _dated_page(client, page)
    rows = [
        ("Đăng ký hội thảo", [("28/12/2026", "2026-12-28")]),
        ("nộp học phí", [("25/12/2026", "2026-12-25")]),
    ]
    board = remote_import(page, rows, reference_date="2026-12-10")
    fee = next(t for t in board["events"] if t["action"] == "Nộp học phí")
    assert fee["due"] == "2026-12-25"
    assert board["changes"][-1]["kind"] == "revised"
    assert remote_import(page, rows, reference_date="2026-12-10") == board


def test_older_merge_preserves_current_page_for_switch(client, remote_import):
    line = "Nộp hồ sơ | Hạn 20/12/2026"
    target = _dated_page(client, line)["events"][0]
    page = line + "\nĐăng ký hội thảo | Hạn 28/12/2026"
    _dated_page(client, page)
    source = next(
        t for t in _dated_page(client, line, 1, "other")["events"] if t["stream"] == "other"
    )
    result = client.post(
        "/v1/events/" + source["id"] + "/merge", json=dict(version=1, into=target["id"])
    )
    assert result.status_code == 200
    board = remote_import(
        page, [("Nộp hồ sơ", []), ("Đăng ký hội thảo", [])], reference_date="2026-12-10"
    )
    assert len(board["events"]) == 2 and all(
        t["extractor"] == "bamibert-space" for t in board["events"]
    )


def test_switch_discovers_missing_action_on_superseded_page(client, remote_import):
    page = "Nộp hồ sơ | Hạn 20/12/2026 | xem Đăng ký hội thảo"
    _post(client, page)
    _post(client, "Nộp hồ sơ | Hạn 27/12/2026")
    board = remote_import(page, [("Nộp hồ sơ", []), ("Đăng ký hội thảo", [])])
    assert {t["action"]: t["due"] for t in board["events"]} == {
        "Nộp hồ sơ": "2026-12-27",
        "Đăng ký hội thảo": None,
    }


def test_seen_rejects_discarded_verdict(client, remote_import):
    task = remote_import("Nộp hồ sơ đã bị hủy.", [("Nộp hồ sơ", [])])["events"][0]
    path = "/v1/events/" + task["id"] + "/seen"
    payload = dict(version=1, verified_status="cancelled")
    assert client.post(path, json=payload).status_code == 422
    payload["confirm_status_review"] = True
    assert client.post(path, json=payload).status_code == 200
    assert client.post(path, json=payload | {"version": 2}).status_code == 409


def test_explicit_null_resolves_disputed_date(client, remote_import):
    task = _conflicting_notice(remote_import)["events"][0]
    path = "/v1/events/" + task["id"]
    unchanged = expand(client, client.patch(path, json=dict(version=1, status="open")))["events"][0]
    assert unchanged["review_dates"] == ["due"]
    result = client.patch(path, json=dict(version=2, due=None))
    assert result.status_code == 200
    task = expand(client, result)["events"][0]
    assert task["due"] is None and not task["review_dates"] and not task["extraction_review"]
    assert client.patch(path, json=dict(version=3, due=None)).status_code == 422


def test_review_flags_in_task_list(client, remote_import):
    _conflicting_notice(remote_import)
    remote_import("Nộp hồ sơ đã bị hủy.", [("Nộp hồ sơ", [])])
    row = client.get("/v1/timeline").json()["events"][0]
    assert row["status_review"] and row["extraction_review"]


@pytest.mark.parametrize(
    ("first_day", "later_day"), [(None, None), (10, 10), (None, 10), (10, None)]
)
def test_switch_old_page_respects_import_order(client, remote_import, first_day, later_day):
    page = "Đăng ký hội thảo | Hạn 28/12/2026 | đồng thời nộp học phí trước 20/12/2026"
    later = "Nộp học phí | Hạn 27/12/2026"
    for text, day in [(page, first_day), (later, later_day)]:
        if day is None:
            _post(client, text)
        else:
            _dated_page(client, text, day)
    rows = [
        ("Đăng ký hội thảo", [("28/12/2026", "2026-12-28")]),
        ("nộp học phí", [("20/12/2026", "2026-12-20")]),
    ]
    board = remote_import(page, rows, reference_date="2026-12-10" if first_day else None)
    fee = next(t for t in board["events"] if t["action"] == "Nộp học phí")
    assert fee["due"] == "2026-12-27" and fee["version"] == 1
    assert "earlier" not in fee["attention"]


@pytest.mark.parametrize("include_date", [True, False])
def test_verified_cancel_new_page_other_extractor(client, remote_import, include_date):
    text = "Nộp hồ sơ | Hạn 25/12/2026\nHội thảo | Hủy"
    dates = [("25/12/2026", "2026-12-25")] if include_date else []
    task = remote_import(text, [("Nộp hồ sơ", dates)])["events"][0]
    path = "/v1/events/" + task["id"]
    response = client.post(
        path + "/seen",
        json=dict(version=1, confirm_status_review=True, verified_status="cancelled"),
    )
    assert response.status_code == 200
    board = _post(client, text.replace("Hội thảo", "Hội nghị"))
    current = next(t for t in board["events"] if t["id"] == task["id"])
    assert current["status_verified"] and current["source_status"] == "cancelled"
    assert "resumed" not in current["attention"]
    assert "STATUS:CANCELLED" in client.get(path + "/calendar").text


def test_switch_does_not_restore_removed_action(client, remote_import):
    page = "Nộp hồ sơ | Hạn 20/12/2026"
    _post(client, page)
    task = _post(client, page.replace("20/", "27/"))["events"][0]
    assert (
        client.delete("/v1/events/" + task["id"], params={"version": task["version"]}).status_code
        == 200
    )
    assert not remote_import(page, [("Nộp hồ sơ", [("20/12/2026", "2026-12-20")])])["events"]
    assert _post(client, page.replace("20/", "29/"))["events"][0]["due"] == "2026-12-29"


def test_switch_order_survives_multiple_switches(client, remote_import):
    page = "Đăng ký hội thảo | Hạn 28/12/2026 | đồng thời nộp học phí trước 20/12/2026"
    _post(client, page)
    _post(client, "Nộp học phí | Hạn 27/12/2026")
    rows = [("Đăng ký hội thảo", [])]
    remote_import(page, rows)
    _post(client, page)
    board = remote_import(page, rows + [("nộp học phí", [("20/12/2026", "2026-12-20")])])
    fee = next(t for t in board["events"] if t["action"] == "Nộp học phí")
    assert fee["due"] == "2026-12-27"


def test_switch_newer_undated_page_can_move_deadline(client, remote_import):
    _post(client, "Nộp học phí | Hạn 20/12/2026")
    page = "Đăng ký hội thảo | Hạn 28/12/2026 | đồng thời nộp học phí trước 27/12/2026"
    _post(client, page)
    board = remote_import(
        page, [("Đăng ký hội thảo", []), ("nộp học phí", [("27/12/2026", "2026-12-27")])]
    )
    fee = next(t for t in board["events"] if t["action"] == "Nộp học phí")
    assert fee["due"] == "2026-12-27"


@pytest.mark.parametrize("switch_local", [False, True])
def test_new_cancellation_reopens_verified_schedule(client, remote_import, switch_local):
    if switch_local:
        action = "Nộp hồ sơ"
        line = "Nộp hồ sơ | Hạn 25/12/2026"
        first = line + "\nHội thảo | Hủy"
        latest = line + "\nĐợt nộp hồ sơ này đã bị hủy."
    else:
        action = "nộp học phí"
        first = "Sinh viên nộp học phí trước ngày 25/12/2026, quá hạn sẽ bị hủy kết quả đăng ký."
        latest = first + "\nThông báo mới: đợt thu này đã bị hủy."
    rows = [(action, [("25/12/2026", "2026-12-25")])]
    task = remote_import(first, rows)["events"][0]
    path = "/v1/events/" + task["id"]
    response = client.post(
        path + "/seen",
        json=dict(version=task["version"], confirm_status_review=True, verified_status="scheduled"),
    )
    assert response.status_code == 200
    if switch_local:
        _post(client, first)
    assert "STATUS:CONFIRMED" in client.get(path + "/calendar").text
    board = remote_import(latest, rows)
    updated = next(t for t in board["events"] if t["id"] == task["id"])
    assert updated["status_review"] and not updated["status_verified"]
    assert "STATUS:TENTATIVE" in client.get(path + "/calendar").text
    checked = client.post(
        path + "/seen",
        json=dict(
            version=updated["version"], confirm_status_review=True, verified_status="scheduled"
        ),
    )
    assert checked.status_code == 200
    assert remote_import(latest + "\nLiên hệ phòng đào tạo.", rows) == expand(client, checked)


def test_removed_combined_action_allows_distinct_corrected_spans(client, remote_import):
    page = "Đăng ký hội thảo và nộp học phí trước 25/12/2026 | K24"
    task = _post(client, page)["events"][0]
    assert (
        client.delete("/v1/events/" + task["id"], params={"version": task["version"]}).status_code
        == 200
    )
    board = remote_import(
        page, [("Đăng ký hội thảo", []), ("nộp học phí", [("25/12/2026", "2026-12-25")])]
    )
    assert {t["action"]: t["due"] for t in board["events"]} == {
        "Đăng ký hội thảo": None,
        "nộp học phí": "2026-12-25",
    }


def test_switch_different_prediction_preserves_corrected_baseline(client, remote_import):
    text = "Nộp hồ sơ | Hạn 20/12/2026 | Mã 25/12/2026"
    task = _post(client, text)["events"][0]
    assert (
        client.patch("/v1/events/" + task["id"], json=dict(version=1, due="2026-12-24")).status_code
        == 200
    )
    switched = remote_import(text, [("Nộp hồ sơ", [("25/12/2026", "2026-12-25")])])["events"][0]
    assert switched["due"] == "2026-12-24"
    updated = _post(client, text + " | Moodle")["events"][0]
    assert updated["due"] == "2026-12-24"
    assert not {"earlier", "edit_overridden"}.intersection(updated["attention"])
    assert switched["source_dates"]["due"]["date"] == "2026-12-20"
    assert _post(client, text.replace("20/", "28/"))["events"][0]["due"] == "2026-12-28"


@pytest.mark.parametrize("second_role", ["DEADLINE", "EVENT_TIME"])
def test_duplicate_remote_argument(client, monkeypatch, second_role):
    from smartnotice.app import bamibert

    text = "Nộp hồ sơ trước 20/12/2026."

    def span(value, label):
        start = text.index(value)
        return dict(text=value, label=label, start=start, end=start + len(value))

    day = dict(
        **span("20/12/2026", "TIME"), role="DEADLINE", date="2026-12-20", inferred_year=False
    )
    event = dict(action=span("Nộp hồ sơ", "ACTION"), arguments=[day, day | {"role": second_role}])
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    monkeypatch.setattr(bamibert, "_request", lambda *_: {"events": [event]})
    response = client.post(
        "/v1/notices", json=dict(kind="web", stream="course", text=text, use_bamibert=True)
    )
    task = expand(client, response)["events"][0]
    if second_role == "DEADLINE":
        assert len(task["arguments"]) == 1 and task["due"] == "2026-12-20"
    else:
        assert set(task["review_dates"]) == {"due", "event_date"}
        assert task["due"] is None and task["event_date"] is None


def test_watcher_resend_keeps_manual_remote_choice(client, remote_import):
    from smartnotice.app.contracts import WebInput
    from smartnotice.app.watchers import submit

    text = "Nộp hồ sơ | Hạn 20/12/2026"
    item = WebInput(kind="web", stream="course", text=text)
    submit(client, item)
    remote = remote_import(text, [("Nộp hồ sơ", [])])
    submit(client, item)
    assert expand(client, client.get("/v1/timeline")) == remote
    assert _post(client, text)["events"][0]["due"] == "2026-12-20"


def test_corrected_deadline_survives_poll_switches_and_stale_replay(client, remote_import):
    from smartnotice.app.contracts import WebInput
    from smartnotice.app.watchers import submit

    page = "Nộp hồ sơ | Hạn 20/12/2026 | Mã 25/12/2026"
    task = _post(client, page)["events"][0]
    url = "/v1/events/" + task["id"]
    assert client.patch(url, json=dict(version=1, due="2026-12-24")).status_code == 200
    watcher = WebInput(kind="web", stream="course", text=page)
    for dates in ([("25/12/2026", "2026-12-25")], [], [("25/12/2026", "2026-12-25")]):
        board = remote_import(page, [("Nộp hồ sơ", dates)])
        submit(client, watcher)
        assert expand(client, client.get("/v1/timeline")) == board
        for state in (board, _post(client, page)):
            (current,) = state["events"]
            assert current["id"] == task["id"]
            assert current["due"] == "2026-12-24"
            assert current["source_dates"]["due"]["date"] == "2026-12-20"
            assert "edit_overridden" not in current["attention"]
    assert _post(client, page + " | Moodle")["events"][0]["due"] == "2026-12-24"
    updated = _post(client, page.replace("20/", "28/"))
    assert updated["events"][0]["due"] == "2026-12-28"
    assert remote_import(page, [("Nộp hồ sơ", [("25/12/2026", "2026-12-25")])]) == updated


@pytest.mark.parametrize(
    "case", ["local_missing", "different", "remote_conflict", "remote_missing"]
)
def test_second_import_with_new_extractor_keeps_date(client, remote_import, case):
    action = "Nộp hồ sơ"
    text = action + (
        " | trước 20/12/2026" if case == "local_missing" else " | Hạn 20/12/2026 | Mã 25/12/2026"
    )
    dates = [("20/12/2026", "2026-12-20"), ("25/12/2026", "2026-12-25")]

    def remote(page):
        readings = {
            "local_missing": dates[:1],
            "different": dates[1:],
            "remote_conflict": dates,
            "remote_missing": [],
        }
        return remote_import(page, [(action, readings[case])])

    def local(page):
        return _post(client, page)

    first, second = (remote, local) if case == "remote_conflict" else (local, remote)
    original = first(text)["events"][0]
    correction = {"local_missing": "2026-12-18", "remote_conflict": "2026-12-25"}.get(
        case, "2026-12-24"
    )
    path = "/v1/events/" + original["id"]
    assert client.patch(path, json=dict(version=1, due=correction)).status_code == 200
    for page in (text, text + " | Moodle"):
        (task,) = second(page)["events"]
        assert task["due"] == correction and task["edited"] == ["due"]
        assert not {"edit_overridden", "earlier", "later", "removed"}.intersection(
            task["attention"]
        )
    assert "202612" + correction[-2:] in client.get(path + "/calendar").text
    updated = action + " | Hạn 28/12/2026"
    if second is local:
        board = local(updated)
    else:
        board = remote_import(updated, [(action, [("28/12/2026", "2026-12-28")])])
    (task,) = board["events"]
    assert task["due"] == "2026-12-28" and not task["edited"]
    assert "edit_overridden" in board["changes"][-1]["alerts"]


@pytest.mark.parametrize("first", ["local", "remote", "undated"])
def test_undated_cancellation_preserves_edit_and_readings(client, remote_import, first):
    action = "Nộp hồ sơ"
    page = action + (
        " | trước 20/12/2026" if first == "undated" else " | Hạn 20/12/2026 | Mã 25/12/2026"
    )

    def remote(text):
        day = "20" if first == "undated" else "25"
        dates = [] if "hủy" in text else [(day + "/12/2026", "2026-12-" + day)]
        return remote_import(text, [(action, dates)])

    def local(text):
        return _post(client, text)

    initial, other = (remote, local) if first == "remote" else (local, remote)
    task = initial(page)["events"][0]
    assert (
        client.patch("/v1/events/" + task["id"], json=dict(version=1, due="2026-12-24")).status_code
        == 200
    )
    switched = other(page)["events"][0]
    cancelled = action + (" | Hủy" if first == "remote" else " đã bị hủy.")
    for text in (cancelled, page + " | Moodle"):
        board = other(text)
        (current,) = board["events"]
        assert current["edited"] == ["due"] and current["due"] == "2026-12-24"
        assert current["date_baselines"] == switched["date_baselines"]
        assert "edit_overridden" not in board["changes"][-1]["alerts"]


@pytest.mark.parametrize("local_date", [True, False])
def test_edit_after_switch_remembers_first_reading(client, remote_import, local_date):
    page = "Nộp hồ sơ | " + ("Hạn " if local_date else "trước ") + "20/12/2026 | Mã 25/12/2026"
    _post(client, page)
    task = remote_import(page, [("Nộp hồ sơ", [("25/12/2026", "2026-12-25")])])["events"][0]
    assert (
        client.patch(
            "/v1/events/" + task["id"], json=dict(version=task["version"], due="2026-12-24")
        ).status_code
        == 200
    )
    board = _post(client, page + " | Moodle")
    assert board["events"][0]["due"] == "2026-12-24"
    assert "edit_overridden" not in board["changes"][-1]["alerts"]
    changed = _post(client, "Nộp hồ sơ | Hạn 28/12/2026")
    assert changed["events"][0]["due"] == "2026-12-28"


@pytest.mark.parametrize("remote_first", [False, True])
@pytest.mark.parametrize("last_day", [28, 20])
def test_new_deadline_retires_previous_extractor_reading(
    client, remote_import, remote_first, last_day
):
    def ingest(day, remote, suffix=""):
        value = f"{day}/12/2026"
        page = f"Nộp hồ sơ | Hạn {value}{suffix}"
        if remote:
            return remote_import(page, [("Nộp hồ sơ", [(value, f"2026-12-{day}")])])
        return _post(client, page)

    ingest(20, remote_first)
    task = ingest(28, not remote_first)["events"][0]
    path = "/v1/events/" + task["id"]
    assert (
        client.patch(path, json=dict(version=task["version"], due="2026-12-27")).status_code == 200
    )
    board = ingest(last_day, remote_first, " | Moodle")
    (updated,) = board["events"]
    alerts = board["changes"][-1]["alerts"]
    if last_day == 28:
        assert updated["due"] == "2026-12-27" and updated["edited"] == ["due"]
        assert not {"edit_overridden", "later", "earlier"}.intersection(alerts)
    else:
        assert updated["due"] == "2026-12-20" and not updated["edited"]
        assert {"edit_overridden", "earlier"} <= set(alerts)
    assert updated["due"].replace("-", "") in client.get(path + "/calendar").text
