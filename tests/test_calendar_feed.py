"""Check saved workspaces and calendar subscriptions with a temporary SQLite file."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from smartnotice.app.api import create_app
from smartnotice.app.extraction import extract_demo
from smartnotice.app.store import RETENTION_SECONDS, Store

TEXT = "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo"


def _session(client, **options):
    response = client.post("/v1/sessions", json=options)
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


def _post(client, text=TEXT, headers=None):
    response = client.post(
        "/v1/notices", json={"stream": "course", "kind": "web", "text": text}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def db(tmp_path):
    return Store(tmp_path / "saved" / "workspaces.sqlite3")


@pytest.fixture
def client(db):
    with TestClient(create_app(store=db)) as api:
        api.headers.update(_session(api))
        api.put("/v1/profile", json={"cohort": 2024})
        yield api


def test_calendar_is_disabled_without_a_store():
    with TestClient(create_app()) as api:
        api.headers.update(_session(api))
        assert api.post("/v1/calendar").status_code == 503


def test_saved_calendar_follows_reschedules_without_a_bearer_token(client, db):
    assert not db.path.exists()
    link = client.post("/v1/calendar").json()
    assert link["path"].startswith("/calendar/") and link["key"]
    assert client.get("/v1/timeline").json()["calendar"] == link["path"]
    assert client.post("/v1/calendar").status_code == 409
    _post(client)
    feed = client.get(link["path"], headers={"Authorization": ""})
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("text/calendar")
    assert "DTSTART;VALUE=DATE:20261218" in feed.text and "SEQUENCE:1" in feed.text
    _post(client, TEXT.replace("18/", "22/"))
    feed = client.get(link["path"], headers={"Authorization": ""}).text
    assert "DTSTART;VALUE=DATE:20261222" in feed and "SEQUENCE:2" in feed
    assert "DTSTART;VALUE=DATE:20261218" not in feed
    assert "Cổng đào tạo" not in feed and "K24" not in feed


def test_feed_lists_only_applicable_tasks_and_marks_source_cancellation(client):
    link = client.post("/v1/calendar").json()
    _post(client, TEXT + "\nĐăng ký thực tập | K23 | Hạn 19/12/2026")
    feed = client.get(link["path"]).text
    assert feed.count("BEGIN:VEVENT") == 1 and "Đăng ký thực tập" not in feed
    _post(client, "Đăng ký học phần | K24 | Hạn 18/12/2026 | Đã hủy")
    feed = client.get(link["path"]).text
    assert "STATUS:CANCELLED" in feed and "SUMMARY:[Hủy] Hạn: Đăng ký học phần" in feed
    _post(client, "Hội thảo AI | K24 | Diễn ra 27/12/2026")
    _post(client, "Hội thảo AI | Hủy")
    feed = client.get(link["path"]).text
    assert "DTSTART;VALUE=DATE:20261227" in feed and "SUMMARY:[Hủy] Hội thảo AI" in feed


def test_workspace_survives_restart_and_reopens_by_key(db):
    with TestClient(create_app(store=db)) as api:
        api.headers.update(_session(api))
        link = api.post("/v1/calendar").json()
        before = _post(api)
    row = sqlite3.connect(db.path).execute("SELECT * FROM workspaces").fetchone()
    assert link["key"] not in str(row) and "Cổng đào tạo" in row[2]
    with TestClient(create_app(store=db)) as api:
        assert api.get(link["path"]).status_code == 200
        headers = _session(api, key=link["key"])
        board = api.get("/v1/timeline", headers=headers).json()
        assert board["events"] == before["events"] and board["calendar"] == link["path"]
        other = _session(api, key=link["key"])
        _post(api, TEXT.replace("18/", "22/"), headers=other)
        shared = api.get("/v1/timeline", headers=headers).json()
        assert shared["events"][0]["due"] == "2026-12-22"
        assert api.post("/v1/sessions", json={"key": "x" * 32}).status_code == 404
        assert api.post("/v1/sessions", json={"key": link["key"], "demo": True}).status_code == 422


def test_rotating_and_deleting_the_calendar(client, db):
    link = client.post("/v1/calendar").json()
    fresh = client.post("/v1/calendar/rotate").json()
    assert fresh["key"] is None and fresh["path"] != link["path"]
    assert client.get(link["path"]).status_code == 404
    assert client.get(fresh["path"]).status_code == 200
    assert client.delete("/v1/calendar").status_code == 204
    assert client.get(fresh["path"]).status_code == 404
    assert client.get("/v1/timeline").json()["calendar"] is None
    assert client.delete("/v1/calendar").status_code == 409
    assert sqlite3.connect(db.path).execute("SELECT COUNT(*) FROM workspaces").fetchone() == (0,)


def test_inactive_saved_workspaces_expire(tmp_path):
    now = [time.time()]
    db = Store(tmp_path / "db.sqlite3", clock=lambda: now[0])
    with TestClient(create_app(store=db)) as api:
        link = api.post("/v1/calendar", headers=_session(api)).json()
        now[0] += RETENTION_SECONDS - 10
        assert api.get(link["path"]).status_code == 200
        _session(api, key=link["key"])
        now[0] += RETENTION_SECONDS - 10
        assert api.get(link["path"]).status_code == 200
        now[0] += 20
        assert api.get(link["path"]).status_code == 404
    with TestClient(create_app(store=db)) as api:
        assert api.post("/v1/sessions", json={"key": link["key"]}).status_code == 404


def test_saved_store_capacity_is_enforced(tmp_path):
    with TestClient(create_app(store=Store(tmp_path / "db.sqlite3", limit=1))) as api:
        api.post("/v1/calendar", headers=_session(api)).raise_for_status()
        assert api.post("/v1/calendar", headers=_session(api)).status_code == 503


def _updated(db):
    return sqlite3.connect(db.path).execute("SELECT updated FROM workspaces").fetchone()[0]


def test_only_changes_and_reopening_extend_retention(tmp_path):
    now = [time.time()]
    db = Store(tmp_path / "db.sqlite3", clock=lambda: now[0])
    with TestClient(create_app(store=db)) as api:
        api.headers.update(_session(api))
        link = api.post("/v1/calendar").json()
        (event,) = _post(api)["events"]
        saved = _updated(db)
        now[0] += 60
        _post(api)
        api.post(f"/v1/events/{event['id']}/seen", json={"version": 1}).raise_for_status()
        assert api.delete("/v1/session").status_code == 204
        assert _updated(db) == saved
        _post(api, TEXT.replace("18/", "22/"), headers=_session(api, key=link["key"]))
        assert _updated(db) == saved + 60


def test_store_failure_during_cleanup_does_not_block_sessions(tmp_path):
    class Broken(Store):
        def purge(self):
            raise sqlite3.OperationalError("database is locked")

    with TestClient(create_app(store=Broken(tmp_path / "db.sqlite3"))) as api:
        assert api.post("/v1/sessions", json={}).status_code == 201


def test_sessions_sharing_a_workspace_run_one_import_at_a_time(tmp_path):
    started, release = Event(), Event()

    def slow(notice):
        started.set()
        assert release.wait(10)
        return extract_demo(notice)

    body = {"stream": "course", "kind": "web", "text": TEXT}
    app = create_app(extract=slow, store=Store(tmp_path / "db.sqlite3"))
    with TestClient(app) as api, ThreadPoolExecutor(1) as pool:
        first = _session(api)
        link = api.post("/v1/calendar", headers=first).json()
        second = _session(api, key=link["key"])
        pending = pool.submit(api.post, "/v1/notices", json=body, headers=first)
        try:
            assert started.wait(10)
            assert api.get("/v1/timeline", headers=second).status_code == 200
            busy = api.post("/v1/notices", json=body, headers=second)
            assert (busy.status_code, busy.json()["code"]) == (503, "busy")
        finally:
            release.set()
        board = pending.result(10).json()
        assert api.get("/v1/timeline", headers=second).json() == board
        assert (
            "20261218"
            in api.get("/v1/events/" + board["events"][0]["id"] + "/calendar", headers=second).text
        )
        assert api.delete("/v1/session", headers=first).status_code == 204
        assert api.get("/v1/timeline", headers=second).status_code == 200


def test_saved_workspace_errors_carry_stable_codes(client, tmp_path):
    def code(response):
        return response.status_code, response.json()["code"]

    assert code(client.post("/v1/sessions", json={"key": "x" * 32})) == (404, "not_found")
    assert code(client.get(f"/calendar/{'x' * 32}.ics")) == (404, "not_found")
    assert code(client.post("/v1/calendar/rotate")) == (409, "conflict")
    assert code(client.delete("/v1/calendar")) == (409, "conflict")
    client.post("/v1/calendar").raise_for_status()
    assert code(client.post("/v1/calendar")) == (409, "conflict")
    with TestClient(create_app()) as api:
        response = api.post("/v1/calendar", headers=_session(api))
        assert code(response) == (503, "storage_unavailable")
    with TestClient(create_app(store=Store(tmp_path / "full.sqlite3", limit=0))) as api:
        response = api.post("/v1/calendar", headers=_session(api))
        assert code(response) == (503, "storage_unavailable")


def test_failed_save_is_reported_and_retried_with_the_next_change(db, monkeypatch, caplog):
    def locked(*args):
        raise sqlite3.OperationalError("private-detail")

    with TestClient(create_app(store=db)) as api:
        api.headers.update(_session(api))
        api.put("/v1/profile", json={"cohort": 2024})
        link = api.post("/v1/calendar").json()
        body = {"stream": "course", "kind": "web", "text": TEXT}
        with monkeypatch.context() as patch:
            patch.setattr(db, "save", locked)
            failed = api.post("/v1/notices", json=body)
        assert (failed.status_code, failed.json()["code"]) == (503, "storage_unavailable")
        assert "private-detail" not in failed.text + caplog.text
        assert "20261218" not in api.get(link["path"]).text
        assert len(api.get("/v1/timeline").json()["events"]) == 1
        api.post("/v1/notices", json=body).raise_for_status()
        assert "20261218" in api.get(link["path"]).text
