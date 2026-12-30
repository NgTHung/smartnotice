"""Check the checklist routes with invented accounts, a synthetic page and a mocked provider."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from smartnotice.app import accounts as accounts_module
from smartnotice.app import web_feed
from smartnotice.app.accounts import Accounts
from smartnotice.app.api import create_app
from smartnotice.app.checklist_writer import ChecklistWriter
from smartnotice.app.decisions import LightGBMAdapter
from smartnotice.app.vault import Vault
from smartnotice.app.web_feed import WebFeed
from smartnotice.app.workspaces import TERMS_VERSION, AccountWorkspaces
from smartnotice.collectors.sources import SOURCES

NAME = "uit-student"
URL = "https://ctsv.uit.edu.vn/bai-viet/a"
BODY = "Nộp hồ sơ học bổng | Sinh viên Khoa CNTT | Hạn 30/12/2026 | Nếu đủ 90 tín chỉ"
PROFILE = {"cohort": 2024, "major": "CNTT"}
ITEMS = [
    {
        "id": "a",
        "quote": "Sinh viên Khoa CNTT",
        "question": "Bạn thuộc Khoa CNTT?",
        "expects": "yes",
        "profile": {"majors": ["CNTT"]},
    },
    {
        "id": "b",
        "quote": "đủ 90 tín chỉ",
        "question": "Bạn đã tích lũy đủ 90 tín chỉ?",
        "expects": "yes",
        "profile": None,
    },
]
DRAFT = json.dumps({"items": ITEMS, "routes": [["a", "b"]]})


def page(request):
    return httpx.Response(
        200,
        html=f'<h1 id="page-title">Thông báo học bổng</h1><article>'
        f'<div class="submitted">22/12/2026</div><div class="field-name-body"><p>{BODY}</p>'
        f"</div></article>",
    )


class Provider:
    """Record each call, and hold it back while `gate` is closed."""

    def __init__(self):
        self.calls, self.status = [], 200
        self.started, self.gate = Event(), Event()
        self.gate.set()

    def respond(self, request):
        self.calls.append(request)
        self.started.set()
        assert self.gate.wait(10)
        choice = {"finish_reason": "stop", "message": {"content": DRAFT}}
        return httpx.Response(self.status, json={"choices": [choice]})


@pytest.fixture
def provider():
    return Provider()


@pytest.fixture
def build(tmp_path, monkeypatch, provider):
    """Return a factory that opens the same files again, as a restart does."""
    monkeypatch.setattr(accounts_module, "SCRYPT", (2**4, 8, 1))
    monkeypatch.setattr(web_feed._FeedCollector, "_pause", lambda *_: None)

    def make(**options):
        path = tmp_path / "smartnotice.sqlite3"
        site = httpx.Client(transport=httpx.MockTransport(page))
        endpoint = httpx.Client(transport=httpx.MockTransport(provider.respond))
        made = {
            "accounts": Accounts(path),
            "workspaces": AccountWorkspaces(path, Vault({"0" * 8: bytes(32)})),
            "schools": WebFeed(site, {NAME: SOURCES[NAME]}),
            "predict": LightGBMAdapter(lambda row: (0.1, 0.1, 0.8), threshold=0.9608),
            "checklists": ChecklistWriter(endpoint, model="m/one", key="invented-key"),
        }
        # Without the lifespan the feed does not poll by itself.
        return TestClient(create_app(**(made | options)))

    return make


@pytest.fixture
def client(build):
    return build()


def join(client, username="student-01"):
    body = {"username": username, "password": "mật khẩu thử nghiệm"}
    token = client.post("/v1/auth/register", json=body).json()["token"]
    client.headers["Authorization"] = "Bearer " + token
    client.put("/v1/workspace", json={"terms_version": TERMS_VERSION}).raise_for_status()
    client.put("/v1/profile", json=PROFILE).raise_for_status()


def add(client, body=None):
    response = client.post("/v1/notices", json=body or {"kind": "url", "url": URL})
    assert response.status_code == 200, response.text
    (task,) = response.json()["events"]
    return detail(client, task["id"])


def detail(client, event_id):
    return client.get(f"/v1/events/{event_id}").json()


def ask(client, task):
    return client.post(f"/v1/events/{task['id']}/checklist", json={"version": task["version"]})


def refused(response, status, code):
    assert (response.status_code, response.json()["code"]) == (status, code)


def test_a_student_answers_a_checklist(build, client):
    join(client)
    assert client.get("/v1/auth").json()["checklists"] is True
    before = add(client)
    assert before["checklist_available"] is True
    response = ask(client, before["task"])
    assert response.status_code == 200, response.text
    asked = response.json()
    assert asked["checklist_available"] is False
    assert asked["profile_answers"] == {"a": "yes"}
    checklist = asked["task"]["checklist"]
    assert [(i["quote"], i["question"]) for i in checklist["items"]] == [
        (i["quote"], i["question"]) for i in ITEMS
    ]
    task = asked["task"]
    assert ask(client, task).json() == asked
    answers = {"version": task["version"], "checklist": checklist["id"], "answers": {"b": "yes"}}
    board = client.put(f"/v1/events/{task['id']}/checklist", json=answers)
    assert board.status_code == 200, board.text
    assert board.json()["events"][0]["decision"]["label"] == "APPLIES"

    again = build()
    again.headers["Authorization"] = client.headers["Authorization"]
    stored = detail(again, task["id"])["task"]
    assert stored["checklist"]["answers"] == {"b": "yes"}
    assert stored["decision"]["provider"] == "student-checklist"


def test_only_the_notice_reaches_the_provider(client, provider):
    join(client)
    path = client.post("/v1/calendar").json()["path"]
    task = add(client)["task"]
    answer = {"version": task["version"], "field": "applies", "value": "unsure"}
    client.post(f"/v1/events/{task['id']}/answer", json=answer).raise_for_status()
    ask(client, detail(client, task["id"])["task"]).raise_for_status()
    (call,) = provider.calls
    sent = json.loads(call.content)["messages"][1]["content"]
    assert BODY in sent
    everything = call.content.decode() + str(call.headers) + str(call.url)
    for private in ("student-01", path, path.split("/")[-1], task["id"], '"cohort": ', "unsure"):
        assert private not in everything
    assert "2024" not in everything


def test_no_request_is_made_for_other_tasks(client, provider):
    join(client)
    mail = f"Date: Tue, 1 Dec 2026 09:00:00 +0700\r\nContent-Type: text/plain\r\n\r\n{BODY}"
    eml = base64.b64encode(mail.replace("plain", "plain; charset=utf-8").encode()).decode()
    letter = add(client, {"kind": "email", "stream": "s", "consent_ref": "synthetic", "eml": eml})
    demo = client.post("/v1/demo", json={"empty": True}).json()["token"]
    for number, token in enumerate((None, demo)):
        if token:
            client.headers["Authorization"] = "Bearer " + token
        found = add(client) if number else letter
        assert found["checklist_available"] is False
        refused(ask(client, found["task"]), 409, "conflict")
    assert provider.calls == []


def test_the_service_without_a_model_offers_nothing(build):
    client = build(checklists=None)
    join(client)
    found = add(client)
    assert client.get("/v1/auth").json()["checklists"] is False
    assert found["checklist_available"] is False
    refused(ask(client, found["task"]), 409, "conflict")


def test_an_answer_during_the_call_wins(client, provider):
    join(client)
    task = add(client)["task"]
    provider.gate.clear()
    with ThreadPoolExecutor() as pool:
        asking = pool.submit(ask, client, task)
        assert provider.started.wait(10)
        answer = {"version": task["version"], "field": "applies", "value": "yes"}
        answered = client.post(f"/v1/events/{task['id']}/answer", json=answer)
        provider.gate.set()
        refused(asking.result(10), 409, "conflict")
    assert answered.status_code == 200
    task = detail(client, task["id"])["task"]
    assert (task["decision"]["provider"], task["decision"]["label"]) == ("student", "APPLIES")
    assert task["checklist"] is None


def test_a_second_request_for_the_same_workspace_is_busy(client, provider):
    join(client)
    task = add(client)["task"]
    provider.gate.clear()
    with ThreadPoolExecutor() as pool:
        asking = pool.submit(ask, client, task)
        assert provider.started.wait(10)
        refused(ask(client, task), 503, "busy")
        assert client.get("/v1/timeline").status_code == 200
        provider.gate.set()
        assert asking.result(10).status_code == 200


def test_a_failed_checklist_keeps_the_question(client, provider):
    join(client)
    before = add(client)
    provider.status = 500
    refused(ask(client, before["task"]), 503, "model_unavailable")
    assert detail(client, before["task"]["id"]) == before


def test_the_app_closes_the_writer(build):
    class Writer:
        closed = False

        def close(self):
            self.closed = True

    writer = Writer()
    with build(checklists=writer, schools=None):
        assert not writer.closed
    assert writer.closed
