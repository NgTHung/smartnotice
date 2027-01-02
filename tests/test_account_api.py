"""Check registration and account-owned timelines with invented credentials and notices."""

import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event

import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app import account_routes, api, spaces
from smartnotice.app import accounts as module
from smartnotice.app.accounts import LOGIN_SECONDS, Accounts
from smartnotice.app.api import create_app
from smartnotice.app.clients import ClientLimit
from smartnotice.app.decisions import demo_decision
from smartnotice.app.errors import WorkerUnavailable
from smartnotice.app.extraction import extract_demo
from smartnotice.app.store import SCHEMA, Store
from smartnotice.app.vault import Vault
from smartnotice.app.workspaces import TERMS_VERSION, AccountWorkspaces

ANN, BINH = "student-01", "student-02"
PASSWORD = "mật khẩu thử nghiệm"
TEXT = "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo"
LATER = TEXT.replace("18/", "22/")
KEY, FEED = "k" * 32, "f" * 32


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def cheap_hashes(monkeypatch):
    monkeypatch.setattr(module, "SCRYPT", (2**4, 8, 1))


@pytest.fixture
def build(tmp_path):
    """Return a factory that opens the same files again, as a restart does."""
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
    with TestClient(build()) as api:
        yield api


def register(client, username=ANN, password=PASSWORD):
    return client.post("/v1/auth/register", json={"username": username, "password": password})


def login(client, username=ANN, password=PASSWORD):
    return client.post("/v1/auth/login", json={"username": username, "password": password})


def bearer(response):
    assert response.is_success, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


def accept(client, headers, version=TERMS_VERSION):
    return client.put("/v1/workspace", json={"terms_version": version}, headers=headers)


def join(client, username=ANN):
    headers = bearer(register(client, username))
    accept(client, headers).raise_for_status()
    return headers


def post(client, headers, text=TEXT):
    body = {"kind": "web", "stream": "course", "text": text}
    return client.post("/v1/notices", json=body, headers=headers)


def board(client, headers):
    response = client.get("/v1/timeline", headers=headers)
    return expand(client, response, headers)


def refused(response, status, code):
    assert (response.status_code, response.json()["code"]) == (status, code)


def remove(client, headers, password=PASSWORD):
    return client.request("DELETE", "/v1/me", json={"password": password}, headers=headers)


def test_registration_is_open_by_default_and_logs_in(client):
    assert client.get("/v1/auth").json() == {
        "accounts": True,
        "registration": True,
        "checklists": False,
        "terms_version": TERMS_VERSION,
    }
    response = register(client)
    assert response.status_code == 201
    assert response.json()["expires_in"] == LOGIN_SECONDS
    me = client.get("/v1/me", headers=bearer(response)).json()
    assert me == {"username": ANN, "workspace": False}
    assert login(client).status_code == 200


def test_registration_can_be_closed_without_closing_login(build):
    with TestClient(build(registration=False)) as api:
        assert api.get("/v1/auth").json()["registration"] is False
        refused(register(api), 403, "registration_closed")
        api.app.state.files["accounts"].add(ANN, PASSWORD)
        assert login(api).status_code == 200


def test_a_service_without_account_storage_offers_only_the_demo():
    with TestClient(create_app()) as api:
        options = api.get("/v1/auth").json()
        assert (options["accounts"], options["registration"]) == (False, False)
        refused(register(api), 503, "storage_unavailable")
        refused(login(api), 503, "storage_unavailable")


def test_accounts_and_their_workspaces_are_configured_together(tmp_path):
    with pytest.raises(ValueError, match="workspaces"):
        create_app(accounts=Accounts(tmp_path / "a.sqlite3"))


def test_a_taken_username_keeps_its_password(client):
    register(client).raise_for_status()
    refused(register(client, " STUDENT-01 ", "another invented phrase"), 409, "conflict")
    assert login(client).status_code == 200


@pytest.mark.parametrize(
    ("username", "password", "named"),
    [("sinh viên", PASSWORD, "Username"), (ANN, "too short", "Password")],
)
def test_a_refused_registration_names_the_rule_but_not_the_input(client, username, password, named):
    response = register(client, username, password)
    refused(response, 422, "invalid_input")
    assert named in response.json()["detail"]
    assert username not in response.text and password not in response.text


def test_registrations_are_limited_per_address(build, monkeypatch):
    monkeypatch.setattr(account_routes, "ADDRESS_REGISTRATIONS", 2)
    app = build()
    api = TestClient(app, client=("203.0.113.7", 5000))
    # Input that breaks a rule creates nothing, so it does not use up an attempt.
    for _ in range(3):
        refused(register(api, "x"), 422, "invalid_input")
    register(api, ANN).raise_for_status()
    refused(register(api, ANN), 409, "conflict")
    paused = register(api, BINH)
    refused(paused, 429, "too_many_attempts")
    assert int(paused.headers["Retry-After"]) > 0
    assert login(api).status_code == 200
    assert register(TestClient(app, client=("198.51.100.9", 5000)), BINH).status_code == 201


def test_the_number_of_registered_accounts_is_bounded(build):
    with TestClient(build(max_accounts=1)) as api:
        register(api).raise_for_status()
        refused(register(api, BINH), 503, "storage_unavailable")
        api.app.state.files["accounts"].add(BINH, PASSWORD)  # The operator is not limited.


def test_a_registration_without_a_workspace_ends_with_its_first_login(build):
    with TestClient(build(max_accounts=2)) as service:
        files, clock = service.app.state.files, service.app.state.clock
        register(service).raise_for_status()
        deleted = join(service, BINH)
        service.delete("/v1/workspace", headers=deleted).raise_for_status()
        files["accounts"].add("student-03", PASSWORD)  # The operator's accounts have no expiry.
        clock.now += LOGIN_SECONDS - 1
        refused(register(service, "student-04"), 503, "storage_unavailable")
        login(service).raise_for_status()  # A later login does not extend the account.
        clock.now += 1
        files["accounts"].purge()
        kept = [account["username"] for account in files["accounts"].list()]
        assert kept == [BINH, "student-03"]
        refused(login(service), 401, "invalid_credentials")
        files["accounts"].delete("student-03")
        assert accept(service, bearer(register(service))).status_code == 200


def test_nothing_is_stored_before_the_notice_is_accepted(client):
    headers = bearer(register(client))
    refused(client.get("/v1/timeline", headers=headers), 409, "workspace_required")
    refused(post(client, headers), 409, "workspace_required")
    refused(accept(client, headers, TERMS_VERSION + 1), 409, "conflict")
    assert client.get("/v1/me", headers=headers).json()["workspace"] is False
    assert accept(client, headers).json()["events"] == []
    assert client.get("/v1/me", headers=headers).json()["workspace"] is True


def test_accepting_again_keeps_the_timeline(client):
    headers = join(client)
    post(client, headers).raise_for_status()
    assert len(accept(client, headers).json()["events"]) == 1


def test_a_timeline_survives_a_restart_and_opens_on_a_second_device(build):
    with TestClient(build()) as api:
        headers = join(api)
        api.put("/v1/profile", json={"cohort": 2024}, headers=headers).raise_for_status()
        post(api, headers).raise_for_status()
        before = board(api, headers)
    with TestClient(build()) as api:
        assert board(api, headers) == before
        second = bearer(login(api))
        assert board(api, second) == before
        post(api, second, LATER).raise_for_status()
        assert board(api, headers)["events"][0]["due"] == "2026-12-22"


def test_accounts_cannot_reach_each_other(client):
    ann, binh = join(client), join(client, BINH)
    (event,) = post(client, ann).json()["events"]
    assert board(client, binh)["events"] == []
    path = "/v1/events/" + event["id"]
    for response in (
        client.patch(path, json={"version": 1, "status": "done"}, headers=binh),
        client.post(path + "/seen", json={"version": 1}, headers=binh),
        client.get(path + "/calendar", headers=binh),
        client.get(path, headers=binh),
        client.delete(path + "?version=1", headers=binh),
    ):
        refused(response, 404, "not_found")
    client.delete("/v1/workspace", headers=binh)
    assert board(client, ann)["events"][0]["status"] == "open"


def test_logout_ends_one_login_and_keeps_the_timeline(client):
    first = join(client)
    second = bearer(login(client))
    post(client, first).raise_for_status()
    assert client.post("/v1/auth/logout", headers=first).status_code == 204
    refused(client.get("/v1/timeline", headers=first), 401, "login_required")
    assert len(board(client, second)["events"]) == 1


@pytest.mark.parametrize(
    "revoke",
    [
        lambda accounts: accounts.set_password(ANN, "another invented phrase"),
        lambda accounts: accounts.set_disabled(ANN, True),
        lambda accounts: accounts.delete(ANN),
    ],
    ids=["reset", "disable", "delete"],
)
def test_account_changes_by_the_operator_end_access(client, revoke):
    headers = join(client)
    board(client, headers)
    revoke(client.app.state.files["accounts"])
    refused(client.get("/v1/timeline", headers=headers), 401, "login_required")


def test_a_login_expires(client):
    headers = join(client)
    client.app.state.clock.now += LOGIN_SECONDS
    refused(client.get("/v1/timeline", headers=headers), 401, "login_required")


def test_idle_timelines_leave_memory_but_not_storage(client, monkeypatch):
    headers = join(client)
    post(client, headers).raise_for_status()
    before = board(client, headers)
    now = spaces.monotonic()
    monkeypatch.setattr(spaces, "monotonic", lambda: now + spaces.CACHE_SECONDS + 1)
    loaded = []
    storage = client.app.state.files["workspaces"]
    load = storage.load
    monkeypatch.setattr(storage, "load", lambda account: loaded.append(1) or load(account))
    client.post("/v1/demo", json={})  # Opening a demo runs the periodic cleanup.
    assert board(client, headers) == before
    assert board(client, headers) == before
    assert len(loaded) == 1


def test_a_failed_save_changes_nothing_and_can_be_repeated(client, monkeypatch, caplog):
    headers = join(client)
    post(client, headers).raise_for_status()
    before = board(client, headers)

    def locked(*args):
        raise sqlite3.OperationalError("private-detail")

    with monkeypatch.context() as patch:
        patch.setattr(client.app.state.files["workspaces"], "save", locked)
        failed = post(client, headers, LATER)
        assert board(client, headers) == before
    refused(failed, 503, "storage_unavailable")
    assert "private-detail" not in failed.text + caplog.text
    assert post(client, headers, LATER).json()["events"][0]["due"] == "2026-12-22"


def test_unreadable_stored_data_is_a_storage_failure(build, tmp_path):
    with TestClient(build()) as api:
        headers = join(api)
    other = AccountWorkspaces(tmp_path / "smartnotice.sqlite3", Vault({"1" * 8: bytes(32)}))
    other.clock = Clock()
    with TestClient(build(workspaces=other)) as api:
        refused(api.get("/v1/timeline", headers=headers), 503, "storage_unavailable")


def test_deleting_stored_data_keeps_the_account(client):
    headers = join(client)
    post(client, headers).raise_for_status()
    path = client.post("/v1/calendar", headers=headers).json()["path"]
    assert client.delete("/v1/workspace", headers=headers).status_code == 204
    refused(client.get("/v1/timeline", headers=headers), 409, "workspace_required")
    assert client.get(path).status_code == 404
    assert client.get("/v1/me", headers=headers).json() == {"username": ANN, "workspace": False}
    assert accept(client, headers).json()["events"] == []


@pytest.mark.parametrize("again", [False, True])
def test_a_running_import_cannot_restore_deleted_data(build, again):
    started, release = Event(), Event()

    def slow(notice):
        started.set()
        assert release.wait(10)
        return extract_demo(notice)

    with TestClient(build(extract=slow)) as api, ThreadPoolExecutor(1) as pool:
        headers = join(api)
        pending = pool.submit(post, api, headers)
        try:
            assert started.wait(10)
            assert api.delete("/v1/workspace", headers=headers).status_code == 204
            if again:
                accept(api, headers).raise_for_status()
        finally:
            release.set()
        refused(pending.result(10), 409, "workspace_required")
        assert accept(api, headers).json()["events"] == []


def test_an_import_of_an_account_deleted_by_the_operator_saves_nothing(build):
    def delete_first(notice):
        api.app.state.files["accounts"].delete(ANN)
        return extract_demo(notice)

    with TestClient(build(extract=delete_first)) as api:
        headers = join(api)
        refused(post(api, headers), 409, "workspace_required")
        refused(api.get("/v1/timeline", headers=headers), 401, "login_required")
        assert board(api, join(api))["events"] == []


def test_deleting_an_account_needs_its_password(client):
    headers = join(client)
    path = client.post("/v1/calendar", headers=headers).json()["path"]
    refused(remove(client, headers, "wrong invented phrase"), 401, "invalid_credentials")
    assert board(client, headers)["calendar"] == path
    assert remove(client, headers).status_code == 204
    refused(client.get("/v1/me", headers=headers), 401, "login_required")
    refused(login(client), 401, "invalid_credentials")
    assert client.get(path).status_code == 404
    assert board(client, join(client))["events"] == []


def test_guessing_the_password_for_deletion_is_paused_without_blocking_login(client):
    headers = join(client)
    for _ in range(10):
        refused(remove(client, headers, "wrong invented phrase"), 401, "invalid_credentials")
    refused(remove(client, headers), 429, "too_many_attempts")
    assert login(client).status_code == 200


def test_the_demo_needs_no_account_and_stores_nothing(client):
    headers = bearer(client.post("/v1/demo", json={}))
    assert board(client, headers)["events"]
    refused(client.post("/v1/calendar", headers=headers), 409, "conflict")
    refused(accept(client, headers), 401, "login_required")
    refused(client.get("/v1/me", headers=headers), 401, "login_required")
    assert not client.app.state.files["accounts"].path.exists()
    assert client.delete("/v1/demo", headers=headers).status_code == 204
    refused(client.get("/v1/timeline", headers=headers), 401, "session_required")


def test_a_login_cannot_be_closed_as_a_demo(client):
    headers = join(client)
    refused(client.delete("/v1/demo", headers=headers), 401, "session_required")
    assert board(client, headers)["events"] == []


def save_old(app, state):
    path = app.state.files["store"].path
    with sqlite3.connect(path) as db:
        db.execute(SCHEMA)
        db.execute(
            "INSERT INTO workspaces VALUES (?, ?, ?, ?)",
            (module.token_hash(KEY), FEED, state, app.state.clock.now),
        )
    db.close()


def old_state(api, texts=(TEXT,)):
    """Return the snapshot an earlier version would have saved for a used timeline."""
    headers = join(api, "earlier-user")
    api.put("/v1/profile", json={"cohort": 2024}, headers=headers).raise_for_status()
    for text in texts:
        post(api, headers, text).raise_for_status()
    account = api.app.state.files["accounts"]
    owner = account.owner(module.token_hash(headers["Authorization"].split()[1]))
    return api.app.state.files["workspaces"].load(owner), board(api, headers)


def move(client, headers, key=KEY):
    return client.post("/v1/workspace/import", json={"key": key}, headers=headers)


def test_an_old_workspace_moves_to_an_account_once(client):
    state, before = old_state(client)
    save_old(client.app, state)
    path = f"/calendar/{FEED}.ics"
    old_feed = client.get(path)
    assert "20261218" in old_feed.text  # Subscriptions keep working before the move.
    ann, binh = join(client), join(client, BINH)
    move(client, ann).raise_for_status()
    assert board(client, ann) == before | {"calendar": path}
    # DTSTAMP holds the time of the request.
    moved, kept = (re.sub("DTSTAMP:.*", "", feed.text) for feed in (client.get(path), old_feed))
    assert moved == kept
    refused(move(client, binh), 404, "not_found")
    post(client, ann, LATER).raise_for_status()
    assert "20261222" in client.get(path).text


def test_an_old_workspace_never_replaces_tasks(client):
    state, _ = old_state(client)
    save_old(client.app, state)
    headers = join(client)
    post(client, headers, LATER).raise_for_status()
    before = board(client, headers)
    refused(move(client, headers), 409, "conflict")
    assert board(client, headers) == before
    assert client.get(f"/calendar/{FEED}.ics").status_code == 200


def test_a_moved_timeline_fills_only_the_empty_fields_of_the_profile(client):
    state, _ = old_state(client)  # Its profile holds the admission year 2024 only.
    save_old(client.app, state)
    headers = join(client)
    client.put("/v1/profile", json={"major": "CNTT"}, headers=headers).raise_for_status()
    move(client, headers).raise_for_status()
    profile = board(client, headers)["profile"]
    assert (profile["cohort"], profile["major"]) == (2024, "CNTT")


def test_the_profile_of_the_account_decides_the_moved_tasks(client):
    state, before = old_state(client)
    assert before["events"][0]["decision"]["label"] == "APPLIES"
    save_old(client.app, state)
    headers = join(client)
    client.put("/v1/profile", json={"cohort": 2025}, headers=headers).raise_for_status()
    move(client, headers).raise_for_status()
    after = board(client, headers)
    assert after["profile"]["cohort"] == 2025
    assert after["events"][0]["decision"]["label"] == "NOT_APPLIES"


def test_a_moved_timeline_never_replaces_a_calendar_link(client):
    state, _ = old_state(client)
    save_old(client.app, state)
    headers = join(client)
    path = client.post("/v1/calendar", headers=headers).json()["path"]
    refused(move(client, headers), 409, "conflict")
    assert board(client, headers)["calendar"] == path
    assert client.get(path).status_code == 200
    assert client.get(f"/calendar/{FEED}.ics").status_code == 200
    client.delete("/v1/calendar", headers=headers).raise_for_status()
    assert move(client, headers).json()["calendar"] == f"/calendar/{FEED}.ics"


def test_a_client_that_follows_changes_reloads_after_a_move(client):
    state, before = old_state(client, (TEXT, LATER, TEXT.replace("18/", "24/")))
    save_old(client.app, state)
    headers = join(client)
    (event,) = post(client, headers, LATER).json()["events"]
    path = f"/v1/events/{event['id']}?version=1"
    cursor = client.delete(path, headers=headers).json()["last_change"]
    assert cursor < before["last_change"]
    last = move(client, headers).json()["last_change"]
    missed = client.get(f"/v1/changes?after={cursor}", headers=headers)
    refused(missed, 410, "history_removed")
    assert client.get(f"/v1/changes?after={last}", headers=headers).json() == []
    assert board(client, headers)["changes"] == before["changes"]


def test_guessing_old_workspace_keys_is_paused(client):
    headers = join(client)
    for _ in range(10):
        refused(move(client, headers, "x" * 32), 404, "not_found")
    refused(move(client, headers, "x" * 32), 429, "too_many_attempts")


def test_the_session_routes_are_gone(client):
    assert client.post("/v1/sessions", json={}).status_code in (404, 405)
    assert client.delete("/v1/session").status_code in (404, 405)


@pytest.mark.parametrize("cached", [True, False])
def test_ended_tasks_leave_the_stored_timeline(client, monkeypatch, cached):
    ann, binh = join(client), join(client, BINH)
    post(client, ann).raise_for_status()
    post(client, binh, "Nộp đơn | K24 | Hạn 18/12/2090").raise_for_status()
    files = client.app.state.files["workspaces"]
    held = spaces.Spaces(demo_decision, ClientLimit(), files)
    if cached:
        for account in files.accounts():
            held.owned(account)
    held.prune(datetime.now(UTC).date() + timedelta(days=365))
    monkeypatch.setattr(spaces, "CACHE_SECONDS", 0)
    client.post("/v1/demo", json={})  # Drops the cached timelines of the service.
    assert board(client, ann)["events"] == []
    assert len(board(client, binh)["events"]) == 1


def test_an_unreadable_timeline_does_not_stop_the_cleanup(client, caplog):
    for username in (ANN, BINH):
        post(client, join(client, username)).raise_for_status()
    files = client.app.state.files["workspaces"]
    first, second = files.accounts()
    with sqlite3.connect(files.path) as db:
        db.execute("UPDATE workspaces SET state = x'00' WHERE account_id = ?", (first,))
    late = datetime.now(UTC).date() + timedelta(days=3650)
    spaces.Spaces(demo_decision, ClientLimit(), files).prune(late)
    assert '"events":[]' in files.load(second)
    assert "storage_unavailable" in caplog.text and first not in caplog.text


def test_a_storage_failure_does_not_end_the_cleanup(build, monkeypatch, caplog):
    with TestClient(build()) as service:
        join(service)
    app = build()
    storage = app.state.files["workspaces"]
    pruned, list_accounts, calls = Event(), storage.accounts, []

    def locked_once():
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("private-detail")
        return list_accounts()

    monkeypatch.setattr(api, "CLEANUP_SECONDS", 0.01)
    monkeypatch.setattr(storage, "accounts", locked_once)
    monkeypatch.setattr(spaces.Spaces, "_prune", lambda *args: pruned.set())
    with TestClient(app):
        assert pruned.wait(10)  # The next cycle repeats it, not the next day.
    assert "OperationalError at" in caplog.text and "private-detail" not in caplog.text


def test_an_unexpected_failure_does_not_end_the_cleanup(monkeypatch, caplog):
    monkeypatch.setattr(api, "CLEANUP_SECONDS", 0.01)
    again, calls = Event(), []

    def broken(self):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("private-detail")
        again.set()

    monkeypatch.setattr(spaces.Spaces, "expire", broken)
    with TestClient(create_app()):
        assert again.wait(10)
    assert "RuntimeError at" in caplog.text and "private-detail" not in caplog.text


def test_remote_quota_reserves_capacity_for_accounts(client, monkeypatch):
    from smartnotice.app import api

    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    monkeypatch.setattr(api, "extract_bamibert", extract_demo)
    account = join(client)
    data = dict(kind="web", stream="course", text=TEXT, use_bamibert=True)

    def submit(headers):
        return client.post("/v1/notices", headers=headers, json=data)

    for i in range(9):
        monkeypatch.setattr(api, "address", lambda request, i=i: f"demo-{i}")
        demo = bearer(client.post("/v1/demo", json={"empty": True}))
        response = submit(demo)
        if i < 8:
            assert response.status_code == 200
        else:
            assert response.status_code == 429 and int(response.headers["Retry-After"]) > 0
        client.delete("/v1/demo", headers=demo)
    monkeypatch.setattr(api, "address", lambda request: "account")
    assert submit(account).status_code == 200


def test_two_worker_failures_compete_for_one_space_call(build, monkeypatch):
    barrier = Barrier(2, timeout=0.75)
    space_calls = []
    served = False

    def worker_extract(notice):
        barrier.wait()
        if not served:
            raise WorkerUnavailable("Unavailable")
        return extract_demo(notice)

    def space_extract(notice):
        space_calls.append(notice.doc_id)
        return extract_demo(notice)

    monkeypatch.setattr(api, "worker_configured", lambda: True)
    monkeypatch.setattr(api, "space_configured", lambda: True)
    monkeypatch.setattr(api, "extract_worker", worker_extract)
    monkeypatch.setattr(api, "extract_bamibert", space_extract)
    monkeypatch.setattr(api, "REMOTE_IMPORTS_PER_HOUR", 1)
    with (
        TestClient(build(max_extractions=2, clients=ClientLimit(pending=1))) as client,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        account = join(client)
        demo = bearer(client.post("/v1/demo", json={"empty": True}))

        def submit(headers, stream):
            data = dict(kind="web", stream=stream, text=TEXT, use_bamibert=True)
            return client.post("/v1/notices", headers=headers, json=data)

        def concurrent(stream):
            requests = [pool.submit(submit, headers, stream) for headers in (account, demo)]
            try:
                return [request.result(timeout=1) for request in requests]
            finally:
                if not all(request.done() for request in requests):
                    barrier.abort()

        results = sorted(concurrent("course"), key=lambda response: response.status_code)
        assert results[0].status_code == 200
        refused(results[1], 429, "rate_limited")
        assert "hourly limit" in results[1].json()["detail"]
        assert len(space_calls) == 1

        # One account and one demo need both remote slots, including the demo permit.
        served = True
        assert [response.status_code for response in concurrent("next")] == [200, 200]
        assert len(space_calls) == 1


def test_clearing_the_calendar_keeps_everything_but_the_tasks(build):
    with TestClient(build()) as client:
        ann, binh = join(client), join(client, BINH)
        client.put("/v1/profile", json={"cohort": 2024}, headers=ann).raise_for_status()
        link = client.post("/v1/calendar", headers=ann).json()
        code = client.post("/v1/agents/pairing-codes", headers=ann).json()["code"]
        paired = {"code": code, "name": "laptop"}
        client.post("/v1/agents", json=paired).raise_for_status()
        for headers in (ann, binh):
            post(client, headers).raise_for_status()
        before = board(client, ann)

        response = client.delete("/v1/events", headers=ann)
        assert response.status_code == 200, response.text
        cleared = response.json()
        assert cleared["events"] == [] and cleared["changed"] == []
        assert cleared["profile"] == before["profile"] and cleared["profile"]["cohort"] == 2024
        assert cleared["calendar"] == link["path"]
        assert "SUMMARY" not in client.get(link["path"]).text
        assert [a["name"] for a in client.get("/v1/agents", headers=ann).json()] == ["laptop"]
        assert len(board(client, binh)["events"]) == 1
        missed = client.get(f"/v1/changes?after={before['last_change']}", headers=ann)
        refused(missed, 410, "history_removed")

    with TestClient(build()) as client:  # The cleared timeline was saved.
        ann = bearer(login(client))
        assert board(client, ann)["events"] == []
        post(client, ann).raise_for_status()
        (task,) = board(client, ann)["events"]
        assert task["version"] == 1 and task["status"] == "open"


def test_clearing_waits_for_a_running_import(build):
    started, release = Event(), Event()

    def slow(notice):
        started.set()
        assert release.wait(10)
        return extract_demo(notice)

    with TestClient(build(extract=slow)) as client, ThreadPoolExecutor(1) as pool:
        ann = join(client)
        running = pool.submit(post, client, ann)
        assert started.wait(10)
        refused(client.delete("/v1/events", headers=ann), 503, "busy")
        release.set()
        running.result().raise_for_status()
        assert client.delete("/v1/events", headers=ann).json()["events"] == []
