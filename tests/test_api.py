"""Check session concurrency and the error contract with invented notices only."""

import re
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import api as service
from smartnotice.app import spaces
from smartnotice.app.accounts import Accounts
from smartnotice.app.api import create_app
from smartnotice.app.clients import ClientLimit
from smartnotice.app.extraction import extract_demo
from smartnotice.app.vault import Vault
from smartnotice.app.workspaces import TERMS_VERSION, AccountWorkspaces
from smartnotice.schemas import Annotation

TEXT = "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo"
WAIT = 10


class HeldExtractor:
    """Pause selected notices so a test controls when their extraction finishes."""

    def __init__(self, *held):
        self.started = {text: Event() for text in held}
        self.release = {text: Event() for text in held}
        self.calls = 0

    def __call__(self, notice):
        self.calls += 1
        if notice.text in self.started:
            self.started[notice.text].set()
            assert self.release[notice.text].wait(WAIT)
        return extract_demo(notice)


def _open(client):
    token = client.post("/v1/demo", json={"empty": True}).json()["token"]
    return {"Authorization": "Bearer " + token}


def _import(client, headers, text=TEXT, stream="course"):
    body = {"kind": "web", "stream": stream, "text": text}
    return client.post("/v1/notices", json=body, headers=headers)


@pytest.fixture
def pool():
    with ThreadPoolExecutor(16) as threads:
        yield threads


@pytest.fixture
def held(pool):
    """Provide a client whose first notice waits; always release it on failure."""
    extract = HeldExtractor(TEXT)
    with TestClient(create_app(extract=extract), raise_server_exceptions=False) as client:
        headers = _open(client)
        pending = pool.submit(_import, client, headers)
        try:
            assert extract.started[TEXT].wait(WAIT)
            yield client, headers, extract, pending
        finally:
            extract.release[TEXT].set()
            pending.result(WAIT)


def test_session_stays_readable_during_extraction(held, pool):
    client, headers, extract, pending = held
    reads = [pool.submit(client.get, "/v1/timeline", headers=headers) for _ in range(8)]
    reads.append(pool.submit(client.get, "/health"))
    assert [read.result(3).status_code for read in reads] == [200] * 9
    assert not pending.done()
    extract.release[TEXT].set()
    assert len(pending.result(WAIT).json()["events"]) == 1


def test_import_uses_the_profile_present_at_commit(held):
    client, headers, extract, pending = held
    assert client.put("/v1/profile", json={"cohort": 2024}, headers=headers).status_code == 200
    extract.release[TEXT].set()
    (event,) = pending.result(WAIT).json()["events"]
    assert event["decision"]["label"] == "APPLIES"


def test_closed_session_rejects_a_finished_extraction(held):
    client, headers, extract, pending = held
    assert client.delete("/v1/demo", headers=headers).status_code == 204
    extract.release[TEXT].set()
    response = pending.result(WAIT)
    assert response.status_code == 401
    assert response.json()["code"] == "session_required"


def test_session_runs_one_import_at_a_time(held):
    client, headers, extract, pending = held
    newer = TEXT.replace("18/", "22/")
    for text in (TEXT, newer):
        response = _import(client, headers, text)
        assert (response.status_code, response.json()["code"]) == (503, "busy")
        assert int(response.headers["retry-after"]) > 0
    assert extract.calls == 1
    extract.release[TEXT].set()
    first = pending.result(WAIT).json()
    assert _import(client, headers).json() == first | {"changed": []}
    assert extract.calls == 1
    (event,) = _import(client, headers, newer).json()["events"]
    assert (event["due"], event["version"]) == ("2026-12-22", 2)


def test_import_is_claimed_before_the_notice_is_prepared(pool, monkeypatch):
    started, release = Event(), Event()
    prepare = service.prepare_input

    def slow(data):
        if data.text == TEXT:
            started.set()
            assert release.wait(WAIT)
        return prepare(data)

    monkeypatch.setattr(service, "prepare_input", slow)
    with TestClient(create_app()) as client:
        headers = _open(client)
        older = pool.submit(_import, client, headers)
        try:
            assert started.wait(WAIT)
            newer = TEXT.replace("18/", "22/")
            assert _import(client, headers, newer).json()["code"] == "busy"
        finally:
            release.set()
            first = older.result(WAIT)
        assert first.status_code == 200
        assert _import(client, headers, newer).json()["events"][0]["due"] == "2026-12-22"


def test_session_survives_an_extraction_longer_than_the_idle_limit(held, monkeypatch):
    client, headers, extract, pending = held
    now = spaces.monotonic()
    monkeypatch.setattr(spaces, "monotonic", lambda: now + spaces.IDLE_SECONDS + 1)
    _open(client)
    extract.release[TEXT].set()
    assert pending.result(WAIT).status_code == 200
    assert client.get("/v1/timeline", headers=headers).status_code == 200


def test_full_extractor_rejects_work_without_blocking_demo_sessions(pool):
    extract = HeldExtractor(TEXT)
    app = create_app(extract=extract, max_extractions=1)
    with TestClient(app) as client:
        headers = _open(client)
        pending = pool.submit(_import, client, headers)
        try:
            assert extract.started[TEXT].wait(WAIT)
            other = _open(client)
            response = _import(client, other)
            assert (response.status_code, response.json()["code"]) == (503, "busy")
            assert int(response.headers["retry-after"]) > 0
            assert client.post("/v1/demo", json={}).status_code == 201
        finally:
            extract.release[TEXT].set()
        assert pending.result(WAIT).status_code == 200
        assert _import(client, other).status_code == 200


def test_demos_leave_an_extraction_slot_to_accounts(pool, tmp_path):
    path = tmp_path / "smartnotice.sqlite3"
    storage = AccountWorkspaces(path, Vault({"0" * 8: bytes(32)}))
    extract = HeldExtractor(TEXT)
    with TestClient(
        create_app(extract=extract, accounts=Accounts(path), workspaces=storage)
    ) as client:
        credentials = {"username": "student-01", "password": "an invented phrase"}
        token = client.post("/v1/auth/register", json=credentials).json()["token"]
        owner = {"Authorization": "Bearer " + token}
        client.put("/v1/workspace", json={"terms_version": TERMS_VERSION}, headers=owner)
        pending = pool.submit(_import, client, _open(client))
        try:
            assert extract.started[TEXT].wait(WAIT)
            assert _import(client, _open(client), "Nộp đơn | K24").json()["code"] == "busy"
            assert _import(client, owner, "Nộp đơn | K24").status_code == 200
        finally:
            extract.release[TEXT].set()
        assert pending.result(WAIT).status_code == 200


def _empty(notice):
    return Annotation(doc_id=notice.doc_id, annotator_id="empty", spans=[], events=[])


def _shifted(notice):
    annotation = extract_demo(notice)
    span = annotation.spans[0]
    moved = span.model_copy(update={"start": span.start + 1})
    return annotation.model_copy(update={"spans": [moved, *annotation.spans[1:]]})


def _raises(error):
    def fail(_):
        raise error

    return fail


@pytest.mark.parametrize(
    ("extract", "status", "code"),
    [
        (_empty, 422, "no_events"),
        (_shifted, 502, "model_invalid_output"),
        (_raises(ValueError("private-detail")), 502, "model_invalid_output"),
        (lambda notice: None, 502, "model_invalid_output"),
        (lambda notice: {"events": []}, 502, "model_invalid_output"),
        (_raises(RuntimeError("private-detail")), 503, "model_unavailable"),
    ],
)
def test_extractor_failures_are_classified_and_release_their_slot(extract, status, code, caplog):
    with TestClient(create_app(extract=extract, max_extractions=1)) as client:
        headers = _open(client)
        for _ in range(2):
            response = _import(client, headers)
            assert (response.status_code, response.json()["code"]) == (status, code)
            assert "private-detail" not in response.text + caplog.text
        if status >= 500:
            assert re.search(code + r": \w+ at .+\.py:\d+", caplog.text)
        assert not client.get("/v1/timeline", headers=headers).json()["events"]


@pytest.mark.parametrize(
    ("predict", "status", "code"),
    [
        (_raises(ValueError("private-detail")), 502, "model_invalid_output"),
        (lambda row: None, 502, "model_invalid_output"),
        (lambda row: {"label": "APPLIES"}, 502, "model_invalid_output"),
        (lambda row: SimpleNamespace(label="UNCLEAR"), 502, "model_invalid_output"),
        (_raises(RuntimeError("private-detail")), 503, "model_unavailable"),
    ],
)
def test_predictor_failure_leaves_the_session_unchanged(predict, status, code):
    with TestClient(create_app(predict=predict)) as client:
        headers = _open(client)
        response = _import(client, headers)
        assert (response.status_code, response.json()["code"]) == (status, code)
        assert "private-detail" not in response.text
        assert not client.get("/v1/timeline", headers=headers).json()["events"]


def test_unexpected_errors_return_json_and_log_no_message(monkeypatch, caplog):
    def broken(self):
        raise RuntimeError("private-detail")

    with TestClient(create_app(), raise_server_exceptions=False) as client:
        headers = _open(client)
        monkeypatch.setattr("smartnotice.app.timeline.Timeline.board", broken)
        response = client.get("/v1/timeline", headers=headers)
    assert response.status_code == 500
    assert response.json()["code"] == "internal"
    assert response.headers["cache-control"] == "no-store"
    assert "RuntimeError" in caplog.text
    assert "private-detail" not in caplog.text + response.text


def test_request_errors_carry_stable_codes():
    with TestClient(create_app()) as client:
        headers = _open(client)
        mail = {"kind": "email", "stream": "mail", "consent_ref": "synthetic"}
        cases = [
            (client.get("/v1/timeline"), 401, "login_required"),
            (client.get("/missing"), 404, "not_found"),
            (client.delete("/health"), 405, "method_not_allowed"),
            (_import(client, headers, "Văn bản tự do"), 422, "invalid_input"),
            (_import(client, headers, " "), 422, "invalid_input"),
            (_import(client, headers, stream="demo-web"), 409, "conflict"),
            (_import(client, headers, "x" * 750001), 413, "too_large"),
            (
                client.patch(
                    "/v1/events/" + "0" * 20,
                    json={"version": 1, "status": "done"},
                    headers=headers,
                ),
                404,
                "not_found",
            ),
        ]
        cases.append(
            (
                client.post(
                    "/v1/notices",
                    content=b'{"kind": "web", "text": "\xff"}',
                    headers=headers | {"Content-Type": "application/json"},
                ),
                422,
                "invalid_input",
            )
        )
        for eml in ("###", "U3ViamVjdDogeA0KDQo="):
            cases.append(
                (
                    client.post("/v1/notices", json=mail | {"eml": eml}, headers=headers),
                    422,
                    "invalid_input",
                )
            )
        for response, status, code in cases:
            assert (response.status_code, response.json()["code"]) == (status, code)
            assert response.json()["detail"]


def test_full_session_and_service_report_distinct_codes(monkeypatch):
    monkeypatch.setattr("smartnotice.app.timeline.MAX_TASKS", 3)
    with TestClient(create_app(clients=ClientLimit(sessions=100))) as client:
        headers = _open(client)
        for index in range(3):
            assert _import(client, headers, "Việc | K24", f"s{index}").status_code == 200
        response = _import(client, headers, "Việc | K24", "last")
        assert (response.status_code, response.json()["code"]) == (409, "session_full")
        for _ in range(63):
            _open(client)
        response = client.post("/v1/demo", json={})
        assert (response.status_code, response.json()["code"]) == (503, "busy")


def test_remote_slots_and_budget_are_independent_of_local_imports(pool, monkeypatch):
    remote = HeldExtractor(TEXT)
    monkeypatch.setattr(service, "extract_bamibert", remote)
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    data = dict(kind="web", stream="course", text=TEXT, use_bamibert=True)
    with TestClient(create_app(max_extractions=1)) as client:
        first, second = _open(client), _open(client)
        pending = pool.submit(client.post, "/v1/notices", headers=first, json=data)
        try:
            assert remote.started[TEXT].wait(WAIT)
            assert _import(client, second).status_code == 200
            assert client.post("/v1/notices", headers=second, json=data).status_code == 503
        finally:
            remote.release[TEXT].set()
            assert pending.result(WAIT).status_code == 200


def test_remote_quota_is_shared_across_sessions(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    monkeypatch.setattr(service, "extract_bamibert", extract_demo)
    monkeypatch.setattr(service, "REMOTE_IMPORTS_PER_HOUR", 1, raising=False)
    data = dict(kind="web", stream="course", text=TEXT, use_bamibert=True)
    with TestClient(create_app()) as client:
        first, second = _open(client), _open(client)
        for _ in range(2):
            assert client.post("/v1/notices", headers=first, json=data).status_code == 200
        limited = client.post("/v1/notices", headers=second, json=data)
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) > 0
        assert _import(client, second).status_code == 200


def test_remote_client_limit_keeps_room_for_others(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake")
    monkeypatch.setattr(service, "extract_bamibert", extract_demo)
    monkeypatch.setattr(service, "REMOTE_IMPORTS_PER_CLIENT", 1, raising=False)
    with TestClient(create_app()) as client:
        data = dict(kind="web", stream="course", text=TEXT, use_bamibert=True)

        def send():
            return client.post("/v1/notices", headers=_open(client), json=data)

        assert send().status_code == 200
        assert send().status_code == 429
        monkeypatch.setattr(service, "address", lambda request: "different")
        assert send().status_code == 200


@pytest.mark.parametrize("reason,expected", [("missing", 503), ("length", 422), ("quota", 429)])
def test_remote_preflight_preserves_local_quota(monkeypatch, reason, expected):
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "" if reason == "missing" else "fake")
    monkeypatch.setattr(service, "extract_bamibert", extract_demo)
    monkeypatch.setattr(service, "REMOTE_IMPORTS_PER_CLIENT", 1)
    with TestClient(create_app(clients=ClientLimit(submissions=2))) as client:
        headers = _open(client)
        data = dict(kind="web", stream="course", text=TEXT, use_bamibert=True)
        if reason == "quota":
            assert client.post("/v1/notices", headers=headers, json=data).status_code == 200
            data["stream"] = "other"
        elif reason == "length":
            data["text"] = "a" * 12001
        assert client.post("/v1/notices", headers=headers, json=data).status_code == expected
        if reason != "quota":
            assert client.post("/v1/notices", headers=headers, json=data).status_code == expected
        assert _import(client, headers, stream="local").status_code == 200
