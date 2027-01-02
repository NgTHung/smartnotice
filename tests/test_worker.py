"""Exercise the worker HTTP and CLI contracts with invented notices."""

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event

import pytest
from anyio import fail_after, sleep
from anyio.to_thread import current_default_thread_limiter
from fastapi import FastAPI
from fastapi.testclient import TestClient
from smartnotice import worker
from smartnotice.cli import main
from smartnotice.worker import create_worker, serve

AUTH = {"Authorization": "Bearer secret"}


@pytest.fixture
def worker_client():
    calls = []

    def extract(text, reference_date):
        calls.append((text, reference_date))
        return {"events": []}

    with TestClient(create_worker(extract, token="secret", checkpoint="abc")) as client:
        yield client, calls


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ({"reference_date": "2026-12-01"}, date(2026, 12, 1)),
        ({"reference_date": None}, None),
        ({}, None),
    ],
)
def test_the_worker_returns_the_events(worker_client, reference, expected):
    client, calls = worker_client
    response = client.post("/v1/extract", json={"text": "Nộp hồ sơ.", **reference}, headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {"events": []}
    assert calls == [("Nộp hồ sơ.", expected)]


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, [(b"authorization", b"Bearer s\xe9cret")]],
)
def test_a_caller_without_the_token_is_refused(worker_client, headers):
    client, calls = worker_client
    assert client.get("/health", headers=headers).status_code == 401
    assert client.post("/v1/extract", json={"text": "a"}, headers=headers).status_code == 401
    assert calls == []


def test_health_returns_the_checkpoint(worker_client):
    client, calls = worker_client
    response = client.get("/health", headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {"checkpoint": "abc"}
    assert calls == []


def test_authentication_runs_before_the_body_is_read(worker_client):
    client, calls = worker_client

    def body():
        yield pytest.fail("An unauthorized request must not read the body")

    response = client.post(
        "/v1/extract", content=body(), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 401
    assert client.post("/v1/extract", json={"text": "a" * 16001}).status_code == 401
    assert calls == []


def test_authentication_also_applies_when_the_worker_is_mounted():
    parent = FastAPI()
    parent.mount(
        "/worker", create_worker(lambda *_: {"events": []}, token="secret", checkpoint="abc")
    )
    with TestClient(parent) as client:
        assert client.get("/worker/health").status_code == 401
        assert client.get("/worker/health", headers=AUTH).json() == {"checkpoint": "abc"}


@pytest.mark.parametrize(
    "body",
    [
        b'{"text": "private-detail",',
        b'{"text": "private-detail\xff"}',
        b'{"text": "private-detail", "reference_date": "private-detail"}',
        b'{"text": "private-detail", "reference_date": 0}',
        b'{"text": "private-detail", "extra": "private-detail"}',
        b'{"text": 7}',
        b'{"text": ""}',
        b"{}",
    ],
)
def test_invalid_input_has_a_fixed_response(worker_client, caplog, body):
    client, calls = worker_client
    headers = {**AUTH, "Content-Type": "application/json"}
    response = client.post("/v1/extract", content=body, headers=headers)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid extraction request"}
    assert "private-detail" not in caplog.text
    assert calls == []


def test_length_limit_counts_python_characters(worker_client):
    client, calls = worker_client
    text = "ộ" * 16000
    assert client.post("/v1/extract", json={"text": text}, headers=AUTH).status_code == 200
    assert calls == [(text, None)]
    response = client.post("/v1/extract", json={"text": text + "ộ"}, headers=AUTH)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid extraction request"}
    assert calls == [(text, None)]


def test_a_failure_reveals_no_text(caplog):
    def extract(text, reference_date):
        raise ValueError("private-error")

    with TestClient(create_worker(extract, token="secret", checkpoint="abc")) as client:
        response = client.post("/v1/extract", json={"text": "private-notice"}, headers=AUTH)
    assert response.status_code == 503
    assert response.json() == {"detail": "Extraction unavailable"}
    assert "private-" not in response.text + caplog.text
    assert len(caplog.records) == 1
    assert caplog.records[0].getMessage().startswith("ValueError at ")
    assert caplog.records[0].exc_info is None


def test_a_waiting_extraction_is_refused_when_the_lock_stays_held(monkeypatch):
    monkeypatch.setattr(worker, "_LOCK_WAIT_SECONDS", 0.02, raising=False)
    extracting, release = Event(), Event()
    calls = []

    def extract(text, reference_date):
        calls.append(text)
        if text == "first":
            extracting.set()
            release.wait()
        return {"events": []}

    with (
        TestClient(create_worker(extract, token="secret", checkpoint="abc")) as client,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first = pool.submit(client.post, "/v1/extract", json={"text": "first"}, headers=AUTH)
        try:
            assert extracting.wait(0.5)
            second = pool.submit(client.post, "/v1/extract", json={"text": "second"}, headers=AUTH)
            try:
                response = second.result(timeout=0.5)
            except TimeoutError:
                pytest.fail("The second request waited for the first extraction to finish")
            assert response.status_code == 503
            assert response.json() == {"detail": "Extraction unavailable"}
        finally:
            release.set()
        assert first.result(timeout=0.5).status_code == 200
        assert calls == ["first"]


def test_health_answers_when_extractions_fill_the_sync_pool():
    extracting = Event()
    second_extracting = Event()
    release = Event()

    def extract(text, reference_date):
        if text == "first":
            extracting.set()
            assert release.wait(5)
        else:
            second_extracting.set()
        return {"events": []}

    with (
        TestClient(create_worker(extract, token="secret", checkpoint="abc")) as client,
        ThreadPoolExecutor(max_workers=3) as pool,
    ):
        limiter = client.portal.call(current_default_thread_limiter)
        client.portal.call(setattr, limiter, "total_tokens", 2)

        async def wait_for_full_pool():
            with fail_after(2):
                while limiter.borrowed_tokens < limiter.total_tokens:
                    await sleep(0.01)

        first = pool.submit(client.post, "/v1/extract", json={"text": "first"}, headers=AUTH)
        try:
            assert extracting.wait(2)
            second = pool.submit(client.post, "/v1/extract", json={"text": "second"}, headers=AUTH)
            client.portal.call(wait_for_full_pool)
            health = pool.submit(client.get, "/health", headers=AUTH).result(timeout=1)
            assert health.status_code == 200
            assert health.json() == {"checkpoint": "abc"}
            refused = pool.submit(client.get, "/health").result(timeout=1)
            assert refused.status_code == 401
            assert not second_extracting.is_set()
        finally:
            release.set()
        assert first.result(timeout=5).status_code == second.result(timeout=5).status_code == 200
        assert second_extracting.is_set()


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_worker_has_no_api_documentation_routes(worker_client, path):
    client, _ = worker_client
    assert client.get(path, headers=AUTH).status_code == 404


@pytest.mark.parametrize("token", [None, "", " \t ", "sécure"])
def test_serve_needs_a_token_before_loading_the_model(monkeypatch, tmp_path, token):
    monkeypatch.setattr(worker, "find_spec", lambda _: pytest.fail("Model dependency checked"))
    if token is None:
        monkeypatch.delenv("SMARTNOTICE_WORKER_TOKEN", raising=False)
    else:
        monkeypatch.setenv("SMARTNOTICE_WORKER_TOKEN", token)
    with pytest.raises(ValueError, match="SMARTNOTICE_WORKER_TOKEN"):
        serve(tmp_path, "127.0.0.1", 8100)


@pytest.mark.parametrize("token", ["", " \t ", "sécure"])
def test_create_worker_rejects_an_invalid_token(token):
    with pytest.raises(ValueError, match="token"):
        create_worker(lambda *_: {"events": []}, token=token, checkpoint="abc")


def test_cli_reports_the_optional_extra_when_pytorch_is_missing(monkeypatch, capsys):
    monkeypatch.setenv("SMARTNOTICE_WORKER_TOKEN", "secret")
    monkeypatch.setitem(sys.modules, "torch", None)
    with pytest.raises(SystemExit) as exc:
        main(["worker", "--model", "weights"])
    assert exc.value.code == 1
    message = capsys.readouterr().err
    assert "bamibert" in message
    assert "Traceback" not in message


@pytest.mark.parametrize(
    ("options", "host", "port"),
    [([], "127.0.0.1", 8100), (["--host", "127.0.0.2", "--port", "9000"], "127.0.0.2", 9000)],
)
def test_worker_cli_dispatches_to_serve(monkeypatch, options, host, port):
    calls = []
    monkeypatch.setattr(worker, "serve", lambda *args: calls.append(args))
    main(["worker", "--model", "weights", *options])
    assert calls == [(Path("weights"), host, port)]
