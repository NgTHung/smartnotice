"""Check calendar subscriptions of account timelines with invented notices."""

import base64
import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import accounts as module
from smartnotice.app.accounts import Accounts
from smartnotice.app.api import create_app
from smartnotice.app.store import RETENTION_SECONDS, SCHEMA, Store
from smartnotice.app.vault import Vault
from smartnotice.app.workspaces import TERMS_VERSION, AccountWorkspaces

TEXT = "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo"
CREDENTIALS = {"username": "student-01", "password": "mật khẩu thử nghiệm"}


@pytest.fixture
def storage(tmp_path):
    return AccountWorkspaces(tmp_path / "smartnotice.sqlite3", Vault({"0" * 8: bytes(32)}))


@pytest.fixture
def client(tmp_path, storage, monkeypatch):
    monkeypatch.setattr(module, "SCRYPT", (2**4, 8, 1))
    path = tmp_path / "smartnotice.sqlite3"
    with TestClient(create_app(accounts=Accounts(path), workspaces=storage)) as api:
        token = api.post("/v1/auth/register", json=CREDENTIALS).json()["token"]
        api.headers["Authorization"] = "Bearer " + token
        api.put("/v1/workspace", json={"terms_version": TERMS_VERSION}).raise_for_status()
        api.put("/v1/profile", json={"cohort": 2024}).raise_for_status()
        yield api


def _post(client, text=TEXT):
    body = {"stream": "course", "kind": "web", "text": text}
    response = client.post("/v1/notices", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _feed(client, path):
    """Read a calendar as a calendar app does, without a bearer token."""
    return client.get(path, headers={"Authorization": ""})


def test_the_calendar_follows_reschedules_without_a_bearer_token(client):
    link = client.post("/v1/calendar").json()
    assert link["path"].startswith("/calendar/") and set(link) == {"path"}
    assert client.get("/v1/timeline").json()["calendar"] == link["path"]
    _post(client)
    feed = _feed(client, link["path"])
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("text/calendar")
    assert "DTSTART;VALUE=DATE:20261218" in feed.text and "SEQUENCE:1" in feed.text
    _post(client, TEXT.replace("18/", "22/"))
    feed = _feed(client, link["path"]).text
    assert "DTSTART;VALUE=DATE:20261222" in feed and "SEQUENCE:2" in feed
    assert "DTSTART;VALUE=DATE:20261218" not in feed
    assert "Cổng đào tạo" not in feed and "K24" not in feed


def test_feed_lists_only_applicable_tasks_and_marks_source_cancellation(client):
    path = client.post("/v1/calendar").json()["path"]
    _post(client, TEXT + "\nĐăng ký thực tập | K23 | Hạn 19/12/2026")
    feed = _feed(client, path).text
    assert feed.count("BEGIN:VEVENT") == 1 and "Đăng ký thực tập" not in feed
    _post(client, "Đăng ký học phần | K24 | Hạn 18/12/2026 | Đã hủy")
    feed = _feed(client, path).text
    assert "STATUS:CANCELLED" in feed and "SUMMARY:[Hủy] Hạn: Đăng ký học phần" in feed
    _post(client, "Hội thảo AI | K24 | Diễn ra 27/12/2026")
    _post(client, "Hội thảo AI | Hủy")
    feed = _feed(client, path).text
    assert "DTSTART;VALUE=DATE:20261227" in feed and "SUMMARY:[Hủy] Hội thảo AI" in feed


def test_the_calendar_and_the_dashboard_agree_on_stored_unclear_mail(client, storage):
    path = client.post("/v1/calendar").json()["path"]
    head = "Date: Tue, 1 Dec 2026 09:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8"
    raw = f"{head}\r\n\r\n{TEXT}"
    eml = base64.b64encode(raw.encode()).decode()
    body = {"kind": "email", "stream": "thread", "consent_ref": "synthetic", "eml": eml}
    client.post("/v1/notices", json=body).raise_for_status()
    # An earlier version stored unclear mail as unclear.
    (account,) = storage.accounts()
    state = json.loads(storage.load(account))
    state["events"][0]["decision"] = {"label": "UNCLEAR", "provider": "lightgbm"}
    storage.save(account, json.dumps(state))
    service = create_app(accounts=Accounts(storage.path), workspaces=storage)
    with TestClient(service) as restarted:
        assert _feed(restarted, path).text.count("BEGIN:VEVENT") == 1
        restarted.headers["Authorization"] = client.headers["Authorization"]
        (event,) = restarted.get("/v1/timeline").json()["events"]
    assert event["decision"]["label"] == "APPLIES"


def test_a_replaced_or_removed_link_stops_working_and_keeps_the_timeline(client):
    first = client.post("/v1/calendar").json()["path"]
    board = _post(client)
    second = client.post("/v1/calendar/rotate").json()["path"]
    assert second != first
    assert _feed(client, first).status_code == 404
    assert _feed(client, second).status_code == 200
    assert client.delete("/v1/calendar").status_code == 204
    assert _feed(client, second).status_code == 404
    assert client.get("/v1/timeline").json() == board | {"calendar": None, "changed": []}


def test_calendar_errors_carry_stable_codes(client):
    def code(response):
        return response.status_code, response.json()["code"]

    assert code(client.get(f"/calendar/{'x' * 32}.ics")) == (404, "not_found")
    assert code(client.post("/v1/calendar/rotate")) == (409, "conflict")
    assert code(client.delete("/v1/calendar")) == (409, "conflict")
    client.post("/v1/calendar").raise_for_status()
    assert code(client.post("/v1/calendar")) == (409, "conflict")


def test_calendars_saved_by_earlier_versions_end_with_their_retention(tmp_path):
    now = [time.time()]
    store = Store(tmp_path / "old.sqlite3", clock=lambda: now[0])
    with sqlite3.connect(store.path) as db:
        db.execute(SCHEMA)
        state = '{"profile":{},"events":[],"changes":[],"seen":[],"aliases":{},"pending":[]}'
        db.execute(
            "INSERT INTO workspaces VALUES (?, ?, ?, ?)", ("0" * 64, "f" * 32, state, now[0])
        )
    db.close()
    with TestClient(create_app(store=store)) as api:
        path = f"/calendar/{'f' * 32}.ics"
        now[0] += RETENTION_SECONDS - 10
        assert api.get(path).status_code == 200
        now[0] += 20
        assert api.get(path).status_code == 404


def test_reading_a_missing_old_file_does_not_create_it(tmp_path):
    store = Store(tmp_path / "old.sqlite3")
    with TestClient(create_app(store=store)) as api:
        assert api.get(f"/calendar/{'f' * 32}.ics").status_code == 404
        assert api.post("/v1/demo", json={}).status_code == 201
    assert not store.path.exists()


def test_a_storage_failure_during_cleanup_does_not_block_demos(tmp_path):
    class Broken(Store):
        def purge(self):
            raise sqlite3.OperationalError("database is locked")

    with TestClient(create_app(store=Broken(tmp_path / "old.sqlite3"))) as api:
        assert api.post("/v1/demo", json={}).status_code == 201
