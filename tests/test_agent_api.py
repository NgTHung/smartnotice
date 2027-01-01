"""Check the pairing and upload API with invented accounts and mail."""

import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from threading import Event

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import agent_routes, api
from smartnotice.app import agents as agent_storage
from smartnotice.app.account_routes import ADDRESS_ATTEMPTS
from smartnotice.app.accounts import Accounts
from smartnotice.app.agents import MAX_AGENTS, Agents
from smartnotice.app.clients import ClientLimit
from smartnotice.app.database import RETENTION_SECONDS
from smartnotice.app.errors import WorkerUnavailable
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
    text = re.sub(r"'\s*\+\s*'", "", response.text)
    assert (
        "This data is encrypted on disk, except the names of paired computers and the times "
        "of their uploads. The operator of the server can read all of it. Automatic removal "
        "can miss personal details, so check a notice before you add it."
    ) in text
    assert (
        "If you connect mail, the program on your computer removes personal details and sends "
        "the remaining text and date here. A computer of the SmartNotice team reads the text "
        "to find tasks. If it cannot answer, Hugging Face reads it. "
        "Mail is not used for research or training."
    ) in text
    assert (
        "A task and its history are deleted 90 days after its last date or change. All data is "
        "deleted 180 days after your last login or after you accepted this notice, whichever is "
        "later, or at once when you delete it under Account. Backups of the server can keep it "
        "longer. Your username and login times stay until you delete the account."
    ) in text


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

    def delete_then_issue(agents, account, login):
        workspaces.delete(account)
        return new_code(agents, account, login)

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

    def read(notice, *, authorize):
        authorize()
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
        "filter_version": 4,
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

    def revoke_first(notice, *, authorize):
        authorize()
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

    def delete_workspace(notice, *, authorize):
        authorize()
        assert client.delete("/v1/workspace", headers=owner).status_code == 204
        assert accept(client, owner).json()["events"] == []
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", delete_workspace)
    refused(client.post("/v1/agent/notices", json=upload(), headers=agent), 401, "agent_revoked")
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
    outdated = upload(filter_version=3)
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
    def no_tasks(notice, *, authorize):
        authorize()
        assert notice.reference_date is None and notice.reference_date_origin == "missing"
        return Annotation(doc_id=notice.doc_id, annotator_id="bamibert-space", spans=[], events=[])

    monkeypatch.setattr(api, "extract_worker", no_tasks)
    agent = pair(client, join(client))
    answer = client.post(
        "/v1/agent/notices", json=upload(text="Cảm ơn.", reference_date=None), headers=agent
    )
    refused(answer, 422, "no_events")


@pytest.mark.parametrize("operation", ["password", "disable"])
@pytest.mark.parametrize("duplicate", [False, True])
def test_operator_revocation_cannot_persist_tasks_or_stream_links(
    client, monkeypatch, operation, duplicate
):
    owner = join(client)
    agent = pair(client, owner)
    account = account_id(client, ANN)
    files = client.app.state.files
    if duplicate:
        client.post("/v1/agent/notices", json=upload(), headers=agent).raise_for_status()
    old_state = files["workspaces"].load(account)
    accounts = files["accounts"]
    change = (
        (lambda: accounts.set_password(ANN, "another invented password"))
        if operation == "password"
        else lambda: accounts.set_disabled(ANN, True)
    )
    method = "mail_stream" if duplicate else "commit"
    original = getattr(Timeline, method)
    trackers = []
    use = Workspace.use

    @contextmanager
    def capture(space):
        with use(space) as tracker:
            if space.account == account:
                trackers.append(space)
            yield tracker

    def revoke_before_change(tracker, *args, **kwargs):
        change()
        return original(tracker, *args, **kwargs)

    monkeypatch.setattr(Workspace, "use", capture)
    monkeypatch.setattr(Timeline, method, revoke_before_change)
    data = upload(stream="b" * 32) if duplicate else upload()
    response = client.post("/v1/agent/notices", json=data, headers=agent)
    refused(response, 401, "agent_revoked")
    assert files["workspaces"].load(account) == old_state
    assert trackers[-1].tracker.snapshot().model_dump_json() == old_state


def test_code_issuance_rechecks_the_issuing_login(client, monkeypatch):
    owner = join(client)
    accounts = client.app.state.files["accounts"]
    new_code = Agents.new_code

    def password_changed(agents, *args):
        accounts.set_password(ANN, "another invented password")
        return new_code(agents, *args)

    monkeypatch.setattr(Agents, "new_code", password_changed)
    refused(client.post("/v1/agents/pairing-codes", headers=owner), 401, "login_required")
    with closing(sqlite3.connect(accounts.path)) as db:
        assert db.execute("SELECT count(*) FROM pairing_codes").fetchone() == (0,)


def test_expired_cached_timeline_does_not_return_after_acceptance(client):
    owner = join(client)
    agent = pair(client, owner)
    clock = client.app.state.clock
    clock.now += RETENTION_SECONDS - 30
    client.post("/v1/agent/notices", json=upload(), headers=agent).raise_for_status()
    clock.now += 31
    owner = bearer(login(client))
    assert client.get("/v1/me", headers=owner).json()["workspace"] is False
    refused(client.get("/v1/timeline", headers=owner), 409, "workspace_required")
    assert accept(client, owner).json()["events"] == []
    new_agent = pair(client, owner)
    client.post(
        "/v1/agent/notices", json=upload(text=LATER, stream="b" * 32), headers=new_agent
    ).raise_for_status()
    assert [task["due"] for task in board(client, owner)["events"]] == ["2026-12-22"]


def test_an_expired_workspace_cannot_store_an_inflight_account_import(client, monkeypatch):
    owner = join(client)
    clock = client.app.state.clock
    clock.now += RETENTION_SECONDS - 30
    owner = bearer(login(client))
    # A still-valid login can be issued without changing workspace activity in this fixture.
    account = account_id(client, ANN)
    with sqlite3.connect(client.app.state.files["accounts"].path) as db:
        db.execute(
            "UPDATE accounts SET last_login = ? WHERE id = ?",
            (clock.now - RETENTION_SECONDS + 30, account),
        )
    db.close()

    def replace_while_extracting(notice):
        clock.now += 31
        assert accept(client, owner).json()["events"] == []
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", replace_while_extracting)
    refused(
        client.post(
            "/v1/notices",
            headers=owner,
            json={
                "kind": "web",
                "text": TEXT,
                "stream": "public",
                "use_bamibert": True,
            },
        ),
        409,
        "workspace_required",
    )
    assert board(client, owner)["events"] == []


@pytest.mark.parametrize("operation", ["revoke", "password", "workspace"])
def test_worker_failure_never_routes_revoked_mail_to_the_space(client, monkeypatch, operation):
    owner = join(client)
    agent = pair(client, owner)
    (computer,) = client.get("/v1/agents", headers=owner).json()
    accounts = client.app.state.files["accounts"]
    space_calls = []

    def fail_worker(notice, *, authorize):
        authorize()
        if operation == "password":
            accounts.set_password(ANN, "another invented password")
        else:
            path = "/v1/workspace" if operation == "workspace" else "/v1/agents/" + computer["id"]
            client.delete(path, headers=owner).raise_for_status()
        raise WorkerUnavailable("Test worker failure")

    def space(notice, *, authorize):
        authorize()
        space_calls.append(notice)
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", fail_worker)
    monkeypatch.setattr(api, "space_configured", lambda: True)
    monkeypatch.setattr(api, "extract_bamibert", space)
    response = client.post("/v1/agent/notices", json=upload(), headers=agent)
    assert not space_calls
    refused(response, 401, "agent_revoked")


def test_revoked_uploads_do_not_use_the_shared_space_quota(client, monkeypatch):
    owner = join(client)
    space_calls = []

    def unpair_and_fail(notice, *, authorize):
        authorize()
        (computer,) = client.get("/v1/agents", headers=owner).json()
        client.delete("/v1/agents/" + computer["id"], headers=owner).raise_for_status()
        raise WorkerUnavailable("Test worker failure")

    def fail(notice, *, authorize):
        raise WorkerUnavailable("Test worker failure")

    def space(notice, *, authorize):
        authorize()
        space_calls.append(notice)
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", unpair_and_fail)
    monkeypatch.setattr(api, "space_configured", lambda: True)
    monkeypatch.setattr(api, "extract_bamibert", space)
    for _ in range(api.REMOTE_IMPORTS_PER_CLIENT):
        answer = client.post("/v1/agent/notices", json=upload(), headers=pair(client, owner))
        refused(answer, 401, "agent_revoked")
    assert not space_calls

    monkeypatch.setattr(api, "extract_worker", fail)
    agent = pair(client, owner)
    assert client.post("/v1/agent/notices", json=upload(), headers=agent).json() == {"changed": 1}
    assert len(space_calls) == 1


def test_upload_limit_is_rolling_per_account_and_precedes_preparation(build, monkeypatch, reads):
    clock = Clock()
    original = agent_routes.prepare_mail
    preparations = []

    def prepare(data):
        preparations.append(data)
        return original(data)

    monkeypatch.setattr(agent_routes, "prepare_mail", prepare)
    with TestClient(build(clients=ClientLimit(clock=clock))) as client:
        owner = join(client)
        agents = [pair(client, owner), pair(client, owner, "Desktop")]
        other = pair(client, join(client, BINH))
        for attempt in range(120):
            client.post(
                "/v1/agent/notices", json=upload(), headers=agents[attempt % 2]
            ).raise_for_status()
            if attempt == 0:
                clock.now += 60
        answer = client.post("/v1/agent/notices", json=upload(), headers=agents[1])
        refused(answer, 429, "rate_limited")
        assert answer.headers["Retry-After"] == "3540"
        assert len(preparations) == 120 and len(reads) == 1
        client.post("/v1/agent/notices", json=upload(), headers=other).raise_for_status()
        clock.now += 3540
        client.post("/v1/agent/notices", json=upload(), headers=agents[0]).raise_for_status()
        refused(
            client.post("/v1/agent/notices", json=upload(), headers=agents[0]), 429, "rate_limited"
        )
        assert len(preparations) == 122


def test_agent_lookup_is_read_only_and_refuses_expired_workspace(client, monkeypatch):
    token = pair(client, join(client))["Authorization"].split()[1]
    files = client.app.state.files
    clock = client.app.state.clock
    store = Agents(files["accounts"].path, clock=clock)
    traced = []
    original = agent_storage.connect

    @contextmanager
    def trace(path):
        with original(path) as db:
            db.set_trace_callback(traced.append)
            yield db

    monkeypatch.setattr(agent_storage, "connect", trace)
    assert store.owner(token)
    clock.now += RETENTION_SECONDS
    assert store.owner(token) is None
    assert not any(sql.startswith(("BEGIN", "DELETE", "INSERT", "UPDATE")) for sql in traced)
