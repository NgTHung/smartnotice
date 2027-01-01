"""Check the pairing and management API with invented accounts and computers."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from smartnotice.app.account_routes import ADDRESS_ATTEMPTS
from smartnotice.app.accounts import Accounts
from smartnotice.app.agents import MAX_AGENTS, Agents
from smartnotice.app.api import create_app
from smartnotice.app.store import Store
from smartnotice.app.vault import Vault
from smartnotice.app.workspaces import TERMS_VERSION, AccountWorkspaces
from test_account_api import ANN, BINH, Clock, accept, bearer, join, login, refused, register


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
        app = create_app(**(made | options))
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
    with TestClient(create_app()) as plain:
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
