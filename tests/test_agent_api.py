"""Check the pairing and upload API with invented accounts and mail."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from threading import Event

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import api
from smartnotice.app.account_routes import ADDRESS_ATTEMPTS
from smartnotice.app.accounts import Accounts
from smartnotice.app.agents import MAX_AGENTS, Agents
from smartnotice.app.extraction import extract_demo
from smartnotice.app.spaces import Workspace
from smartnotice.app.store import Store
from smartnotice.app.timeline import Timeline
from smartnotice.app.vault import Vault
from smartnotice.app.workspaces import TERMS_VERSION, AccountWorkspaces
from smartnotice.schemas import Annotation
from test_account_api import (
    ANN,
    BINH,
    LATER,
    TEXT,
    Clock,
    accept,
    bearer,
    board,
    join,
    login,
    refused,
    register,
)


@pytest.fixture
def build(tmp_path):
    """Return a factory that opens the same account and workspace files."""
    clock = Clock()

    def make(**options):
        path = tmp_path / "smartnotice.sqlite3"
        made = {
            "accounts": Accounts(path, clock=clock),
            "workspaces": AccountWorkspaces(path, Vault({"0" * 8: bytes(32)}), clock=clock),
            "store": Store(tmp_path / "old.sqlite3", clock=clock),
        }
        app = api.create_app(**(made | options))
        app.state.files, app.state.clock = made, clock
        return app

    return make


@pytest.fixture
def client(build):
    with TestClient(build()) as service:
        yield service


def code(client, headers):
    response = client.post("/v1/agents/pairing-codes", headers=headers)
    response.raise_for_status()
    return response.json()["code"]


def pair(client, headers, name="Laptop"):
    return bearer(client.post("/v1/agents", json={"code": code(client, headers), "name": name}))


def account_id(client, username):
    path = client.app.state.files["accounts"].path
    with closing(sqlite3.connect(path)) as db:
        (account,) = db.execute(
            "SELECT id FROM accounts WHERE username = ?", (username,)
        ).fetchone()
    return account


def test_the_storage_notice_names_every_recipient(client):
    assert TERMS_VERSION == 2
    response = client.get("/app.js")
    assert response.status_code == 200
    assert "A computer of the SmartNotice team reads the text to find tasks." in response.text
    assert "If it is off, Hugging Face reads it." in response.text


def test_a_computer_is_paired_listed_and_revoked(client):
    owner = join(client)
    answer = client.post("/v1/agents/pairing-codes", headers=owner)
    assert answer.status_code == 201 and answer.json()["expires_in"] == 600
    data = {"code": answer.json()["code"], "name": "Laptop"}
    assert set(client.post("/v1/agents", json=data).json()) == {"token"}
    replay = client.post("/v1/agents", json=data)
    refused(replay, 401, "invalid_credentials")
    assert all(value not in replay.text for value in data.values())
    (computer,) = client.get("/v1/agents", headers=bearer(login(client))).json()
    assert (computer["name"], computer["last_upload"]) == ("Laptop", None)
    clock = client.app.state.clock
    assert datetime.fromisoformat(computer["paired"]) == datetime.fromtimestamp(clock.now, UTC)
    clock.now += 60
    workspaces = client.app.state.files["workspaces"]
    Agents(workspaces.path, clock=clock).uploaded(computer["id"])
    (updated,) = client.get("/v1/agents", headers=owner).json()
    assert datetime.fromisoformat(updated["last_upload"]) == datetime.fromtimestamp(clock.now, UTC)
    path = "/v1/agents/" + computer["id"]
    other = join(client, BINH)
    assert client.get("/v1/agents", headers=other).json() == []
    refused(client.delete(path, headers=other), 404, "not_found")
    assert client.delete(path, headers=owner).status_code == 204
    assert client.get("/v1/agents", headers=owner).json() == []


def test_pairing_attempts_are_limited_per_address(client):
    wrong = {"code": "2222-2222", "name": "Laptop"}
    answers = [client.post("/v1/agents", json=wrong) for _ in range(ADDRESS_ATTEMPTS + 1)]
    assert {a.json()["code"] for a in answers[:-1]} == {"invalid_credentials"}
    refused(answers[-1], 429, "too_many_attempts")
    assert int(answers[-1].headers["Retry-After"]) > 0
    with TestClient(client.app, client=("203.0.113.7", 5000)) as other:
        refused(other.post("/v1/agents", json=wrong), 401, "invalid_credentials")


def test_an_older_storage_notice_blocks_pairing_only(client):
    owner = join(client)
    pair(client, owner)
    files = client.app.state.files
    files["workspaces"].accept_terms(account_id(client, ANN), TERMS_VERSION - 1)
    refused(client.post("/v1/agents/pairing-codes", headers=owner), 409, "terms_outdated")
    assert client.get("/v1/timeline", headers=owner).status_code == 200
    (computer,) = client.get("/v1/agents", headers=owner).json()
    assert client.delete("/v1/agents/" + computer["id"], headers=owner).status_code == 204
    accept(client, owner).raise_for_status()
    assert client.post("/v1/agents/pairing-codes", headers=owner).status_code == 201


def test_a_demo_and_a_service_without_accounts_cannot_pair(client):
    demo = bearer(client.post("/v1/demo", json={}))
    refused(client.post("/v1/agents/pairing-codes", headers=demo), 401, "login_required")
    with TestClient(api.create_app()) as plain:
        refused(
            plain.post("/v1/agents", json={"code": "2222-2222", "name": "PC"}),
            503,
            "storage_unavailable",
        )


def test_a_sixth_computer_cannot_be_paired(client):
    owner = join(client)
    for number in range(MAX_AGENTS):
        pair(client, owner, f"Computer {number + 1}")
    refused(client.post("/v1/agents/pairing-codes", headers=owner), 409, "conflict")


def test_an_account_without_a_workspace_cannot_make_a_code(client):
    owner = bearer(register(client))
    refused(client.post("/v1/agents/pairing-codes", headers=owner), 409, "workspace_required")


def test_a_workspace_deleted_during_code_issuance_returns_workspace_required(client, monkeypatch):
    owner = join(client)
    workspaces = client.app.state.files["workspaces"]
    new_code = Agents.new_code

    def delete_then_issue(agents, account):
        workspaces.delete(account)
        return new_code(agents, account)

    monkeypatch.setattr(Agents, "new_code", delete_then_issue)
    refused(client.post("/v1/agents/pairing-codes", headers=owner), 409, "workspace_required")


@pytest.mark.parametrize(
    ("code_value", "name"),
    [
        ("2222-2222", ""),
        ("2222-2222", "A" * 41),
        ("2222-2222", "My laptop\n"),
        ("2222-2222", "My\u0085laptop"),
        ("A" * 21, "Laptop"),
    ],
)
def test_invalid_pairing_input_is_refused_without_echoing_values(client, code_value, name):
    answer = client.post("/v1/agents", json={"code": code_value, "name": name})
    refused(answer, 422, "invalid_input")
    assert code_value not in answer.text
    assert not name or name not in answer.json()["detail"]


def test_an_agent_token_does_not_grant_account_access(client):
    owner = join(client)
    agent = pair(client, owner)
    (computer,) = client.get("/v1/agents", headers=owner).json()
    path = "/v1/agents/" + computer["id"]
    refused(client.get("/v1/agents", headers=agent), 401, "login_required")
    refused(client.delete(path, headers=agent), 401, "login_required")
    refused(client.post("/v1/agents/pairing-codes", headers=agent), 401, "login_required")


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    notices = []

    def read(notice):
        notices.append(notice)
        return extract_demo(notice)

    monkeypatch.setattr(api, "worker_configured", lambda: True)
    monkeypatch.setattr(api, "extract_worker", read)
    monkeypatch.setattr(api, "space_configured", lambda: False)
    return notices


def upload(**changes):
    return {
        "text": TEXT,
        "redaction_count": 0,
        "reference_date": "2026-12-01",
        "stream": "a" * 32,
        "parser_warnings": [],
        "filter_version": 3,
    } | changes


def test_mail_becomes_a_task_once(client, reads):
    owner = join(client)
    agent = pair(client, owner)
    assert client.post("/v1/agent/notices", json=upload(), headers=agent).json() == {"changed": 1}
    assert client.post("/v1/agent/notices", json=upload(), headers=agent).json() == {"changed": 0}
    # Two computers can read the same mail and derive different streams.
    second = pair(client, owner, "Desktop")
    other = upload(stream="b" * 32)
    assert client.post("/v1/agent/notices", json=other, headers=second).json() == {"changed": 0}
    (task,) = board(client, owner)["events"]
    assert task["source"] == "email" and len(reads) == 1
    assert all(c["last_upload"] for c in client.get("/v1/agents", headers=owner).json())


@pytest.mark.parametrize("reopen", [False, True])
def test_another_computer_revises_the_same_task(build, reads, reopen):
    def revise(client):
        assert client.post(
            "/v1/agent/notices", json=other | {"text": LATER}, headers=second
        ).json() == {"changed": 1}
        assert client.post("/v1/agent/notices", json=upload(text=LATER), headers=first).json() == {
            "changed": 0
        }
        (task,) = board(client, owner)["events"]
        assert task["id"] == original["id"] and task["due"] == "2026-12-22"
        assert len(reads) == 2

    with TestClient(build()) as client:
        owner = join(client)
        first, second = pair(client, owner), pair(client, owner, "Desktop")
        other = upload(stream="b" * 32)
        assert client.post("/v1/agent/notices", json=upload(), headers=first).json() == {
            "changed": 1
        }
        assert client.post("/v1/agent/notices", json=other, headers=second).json() == {"changed": 0}
        (original,) = board(client, owner)["events"]
        if not reopen:
            revise(client)
    if reopen:
        with TestClient(build()) as client:
            revise(client)


def test_a_stream_with_its_own_notice_keeps_its_task(client):
    owner = join(client)
    first, second = pair(client, owner), pair(client, owner, "Desktop")
    other = upload(stream="b" * 32)
    assert client.post("/v1/agent/notices", json=upload(), headers=first).json() == {"changed": 1}
    assert client.post(
        "/v1/agent/notices", json=other | {"text": LATER}, headers=second
    ).json() == {"changed": 1}
    assert client.post("/v1/agent/notices", json=other, headers=second).json() == {"changed": 0}
    before = {task["due"]: task["id"] for task in board(client, owner)["events"]}
    later = LATER.replace("22/", "28/")
    assert client.post(
        "/v1/agent/notices", json=other | {"text": later}, headers=second
    ).json() == {"changed": 1}
    assert {task["due"]: task["id"] for task in board(client, owner)["events"]} == {
        "2026-12-18": before["2026-12-18"],
        "2026-12-28": before["2026-12-22"],
    }


def test_the_service_filters_the_text_again(client, reads):
    text = TEXT + "\nLiên hệ | an.nguyen@gmail.com"
    agent = pair(client, join(client))
    response = client.post(
        "/v1/agent/notices",
        json=upload(text=text, redaction_count=2, parser_warnings=["malformed_message_id"]),
        headers=agent,
    )
    assert response.status_code == 200
    (notice,) = reads
    assert "an.nguyen" not in notice.text and "[EMAIL]" in notice.text
    assert notice.redaction_count == 3
    assert notice.raw_sha256 == sha256(text.encode()).hexdigest()
    assert notice.reference_date == date(2026, 12, 1)
    assert notice.reference_date_origin == "email_header"
    assert notice.parser_warnings == ["malformed_message_id"]


def test_mail_never_reaches_the_demo_extractor(build, monkeypatch):
    monkeypatch.setattr(api, "worker_configured", lambda: False)
    with TestClient(build(extract=lambda notice: pytest.fail("demo extractor"))) as client:
        answer = client.post("/v1/agent/notices", json=upload(), headers=pair(client, join(client)))
    refused(answer, 503, "model_unavailable")


def test_each_token_opens_its_own_routes_only(client):
    owner = join(client)
    agent = pair(client, owner)
    for path in ("/v1/timeline", "/v1/me", "/v1/agents"):
        refused(client.get(path, headers=agent), 401, "login_required")
    refused(client.post("/v1/agent/notices", json=upload(), headers=owner), 401, "agent_revoked")
    refused(client.post("/v1/agent/notices", json=upload()), 401, "agent_revoked")
    refused(client.get("/v1/agent/status", headers=owner), 401, "agent_revoked")
    refused(client.get("/v1/agent/status"), 401, "agent_revoked")


def test_a_computer_revoked_during_extraction_adds_nothing(client, monkeypatch):
    owner = join(client)
    agent = pair(client, owner)

    def revoke_first(notice):
        (computer,) = client.get("/v1/agents", headers=owner).json()
        client.delete("/v1/agents/" + computer["id"], headers=owner).raise_for_status()
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", revoke_first)
    refused(client.post("/v1/agent/notices", json=upload(), headers=agent), 401, "agent_revoked")
    assert board(client, owner)["events"] == []


def test_revocation_waits_until_a_running_commit_finishes(client, monkeypatch):
    owner = join(client)
    agent = pair(client, owner)
    (computer,) = client.get("/v1/agents", headers=owner).json()
    committing, committed, release, revoke_requested = Event(), Event(), Event(), Event()
    outcomes = []
    commit, use, revoke = Timeline.commit, Workspace.use, Agents.revoke

    def hold_commit(tracker, *args, **kwargs):
        committing.set()
        assert release.wait(10)
        changed = commit(tracker, *args, **kwargs)
        committed.set()
        return changed

    @contextmanager
    def observe_use(space):
        if committing.is_set() and not release.is_set():
            revoke_requested.set()
        with use(space) as tracker:
            yield tracker

    def observe_revoke(agents, *args):
        outcomes.append(committed.is_set())
        revoke_requested.set()
        return revoke(agents, *args)

    monkeypatch.setattr(Timeline, "commit", hold_commit)
    monkeypatch.setattr(Workspace, "use", observe_use)
    monkeypatch.setattr(Agents, "revoke", observe_revoke)
    with ThreadPoolExecutor(2) as pool:
        sent = pool.submit(client.post, "/v1/agent/notices", json=upload(), headers=agent)
        try:
            assert committing.wait(10)
            unpaired = pool.submit(client.delete, "/v1/agents/" + computer["id"], headers=owner)
            assert revoke_requested.wait(10)
        finally:
            release.set()
        assert unpaired.result(10).status_code == 204
        assert sent.result(10).json() == {"changed": 1}
    assert outcomes == [True]
    refused(
        client.post("/v1/agent/notices", json=upload(text=LATER), headers=agent),
        401,
        "agent_revoked",
    )


def test_a_workspace_deleted_during_mail_extraction_stays_empty(client, monkeypatch):
    owner = join(client)
    agent = pair(client, owner)

    def delete_workspace(notice):
        assert client.delete("/v1/workspace", headers=owner).status_code == 204
        assert accept(client, owner).json()["events"] == []
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", delete_workspace)
    refused(
        client.post("/v1/agent/notices", json=upload(), headers=agent), 409, "workspace_required"
    )
    assert board(client, owner)["events"] == []
    refused(client.get("/v1/agent/status", headers=agent), 401, "agent_revoked")


def test_the_status_warns_in_the_last_30_days(client):
    agent, clock = pair(client, join(client)), client.app.state.clock

    def status():
        return client.get("/v1/agent/status", headers=agent)

    assert status().json() == {"name": "Laptop", "deletes_on": None}
    end = datetime.fromtimestamp(clock.now + 180 * 86400, UTC).date().isoformat()
    clock.now += 150 * 86400
    assert status().json() == {"name": "Laptop", "deletes_on": end}
    assert client.post("/v1/agent/notices", json=upload(), headers=agent).json() == {"changed": 1}
    clock.now += 31 * 86400
    refused(status(), 401, "agent_revoked")
    refused(client.post("/v1/agent/notices", json=upload(), headers=agent), 401, "agent_revoked")


def test_the_storage_notice_and_filter_version_gate_uploads(client, reads):
    owner = join(client)
    agent = pair(client, owner)
    workspaces = client.app.state.files["workspaces"]
    workspaces.accept_terms(account_id(client, ANN), TERMS_VERSION - 1)
    outdated = upload(filter_version=2)
    refused(client.post("/v1/agent/notices", json=outdated), 401, "agent_revoked")
    refused(client.post("/v1/agent/notices", json=outdated, headers=agent), 409, "terms_outdated")
    accept(client, owner).raise_for_status()
    refused(client.post("/v1/agent/notices", json=outdated, headers=agent), 409, "agent_outdated")
    assert not reads


@pytest.mark.parametrize(
    "changes",
    [
        {"subject": "private@example.invalid"},
        {"parser_warnings": ["an@example.invalid"]},
        {"parser_warnings": ["a" * 65]},
        {"parser_warnings": ["warning"] * 21},
        {"text": " \n "},
        {"text": "a" * 15993 + " a@b.vn"},
    ],
)
def test_invalid_mail_is_refused_without_echoing_values(client, reads, changes):
    agent = pair(client, join(client))
    answer = client.post("/v1/agent/notices", json=upload(**changes), headers=agent)
    refused(answer, 422, "invalid_input")
    assert not reads
    for value in ("private@example.invalid", "an@example.invalid"):
        assert value not in answer.text
    assert agent["Authorization"].split()[1] not in answer.text


def test_mail_without_a_task_gets_no_events(client, monkeypatch):
    def no_tasks(notice):
        assert notice.reference_date is None and notice.reference_date_origin == "missing"
        return Annotation(doc_id=notice.doc_id, annotator_id="bamibert-space", spans=[], events=[])

    monkeypatch.setattr(api, "extract_worker", no_tasks)
    agent = pair(client, join(client))
    answer = client.post(
        "/v1/agent/notices", json=upload(text="Cảm ơn.", reference_date=None), headers=agent
    )
    refused(answer, 422, "no_events")
