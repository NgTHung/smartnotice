"""Check that hung and failing model processes are stopped and replaced.

The extractors below misbehave on request. Every notice is invented.
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import model_processes
from smartnotice.app.api import create_app
from smartnotice.app.contracts import WebInput
from smartnotice.app.errors import Busy, ExtractionTimeout, ModelUnavailable
from smartnotice.app.extraction import extract_demo, prepare_input
from smartnotice.app.model_processes import ModelProcesses

TEXT = "Nộp đơn | K24 | Hạn 18/12/2026"
HANG = "Treo máy | K24"
WAIT = 60  # Starting a process imports the package again.


def misbehave(notice):
    if notice.text == HANG:
        time.sleep(WAIT)
    if notice.text == "Thoát | K24":
        os._exit(1)
    if notice.text == "Sai | K24":
        raise ValueError("private-detail")
    if notice.text == "Hỏng | K24":
        raise RuntimeError("private-detail")
    return extract_demo(notice)


def load_misbehaving():
    return misbehave


def load_broken():
    raise RuntimeError("no weights")


def notice(text=TEXT):
    return prepare_input(WebInput(kind="web", stream="course", text=text))


def ready(models, count=2):
    """Wait until this many processes have loaded their model."""
    deadline = time.monotonic() + WAIT
    while models._idle.qsize() < count:
        assert time.monotonic() < deadline, "the model processes did not start"
        time.sleep(0.02)


@pytest.fixture(scope="module")
def models():
    return ModelProcesses(load_misbehaving, timeout=2)


@pytest.fixture(scope="module")
def client(models):
    with TestClient(create_app(models=models)) as api:
        yield api


@pytest.fixture(autouse=True)
def full(request):
    if "models" in request.fixturenames:
        request.getfixturevalue("client")
        ready(request.getfixturevalue("models"))


def submit(client, text=TEXT):
    token = client.post("/v1/demo", json={"empty": True}).json()["token"]
    body = {"kind": "web", "stream": "course", "text": text}
    return client.post("/v1/notices", json=body, headers={"Authorization": "Bearer " + token})


def test_a_process_extracts_like_the_parser_it_loads(client, models):
    assert models.extract(notice()) == extract_demo(notice())
    assert len(submit(client).json()["events"]) == 1


def test_a_hung_model_is_replaced_while_the_other_process_works(client, models):
    before = {model.process.pid for model in models._models}
    with ThreadPoolExecutor(1) as pool:
        hung = pool.submit(models.extract, notice(HANG))
        while models._idle.qsize() == 2:
            time.sleep(0.01)
        assert models.extract(notice()).events
        assert client.get("/health").status_code == 200
        assert not hung.done()
        with pytest.raises(ExtractionTimeout):
            hung.result(WAIT)
    ready(models)
    after = {model.process.pid for model in models._models}
    assert len(after) == 2 and len(before & after) == 1


def test_a_timeout_reaches_the_user_and_adds_nothing(client):
    response = submit(client, HANG)
    assert (response.status_code, response.json()["code"]) == (503, "extraction_timeout")


@pytest.mark.parametrize(
    ("text", "status", "code"),
    [
        ("Văn bản tự do", 422, "invalid_input"),
        ("Sai | K24", 502, "model_invalid_output"),
        ("Hỏng | K24", 503, "model_unavailable"),
    ],
)
def test_failures_inside_a_process_keep_their_code_and_the_process(
    client, models, caplog, text, status, code
):
    before = set(models._models)
    response = submit(client, text)
    assert (response.status_code, response.json()["code"]) == (status, code)
    assert models._models == before
    assert "private-detail" not in response.text + caplog.text
    if status >= 500:
        assert f"{code}: " in caplog.text and "test_model_processes.py:" in caplog.text


def test_a_process_that_ends_is_replaced(client, models):
    with pytest.raises(ModelUnavailable):
        models.extract(notice("Thoát | K24"))
    ready(models)
    for model in models._models:  # Processes can also end between two notices.
        model.process.kill()
        model.process.join(5)
    assert models.extract(notice()).events


def test_stopping_ends_a_running_extraction_and_every_process():
    models = ModelProcesses(load_misbehaving, count=1)
    models.start()
    ready(models, 1)
    (model,) = models._models
    with ThreadPoolExecutor(1) as pool:
        hung = pool.submit(models.extract, notice(HANG))
        while models._idle.qsize():
            time.sleep(0.01)
        models.stop()
        with pytest.raises(ModelUnavailable):
            hung.result(10)
    assert not model.process.is_alive() and not models._models


def test_a_model_that_cannot_load_is_retried_and_never_offered(monkeypatch, caplog):
    monkeypatch.setattr(model_processes, "IDLE_WAIT_SECONDS", 0)
    models = ModelProcesses(load_broken, count=1)
    models.start()
    try:
        deadline = time.monotonic() + WAIT
        while caplog.text.count("did not start") < 2:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        with pytest.raises(Busy):
            models.extract(notice())
    finally:
        models.stop()
    assert "no weights" not in caplog.text


def test_a_process_the_system_refuses_to_start_is_retried(monkeypatch, caplog):
    models = ModelProcesses(count=1)
    create, connections = models._context.Process, []

    def refuse_once(**options):
        process = create(**options)
        connections.append(options["args"][1])
        if len(connections) == 1:

            def start():
                raise BlockingIOError("private-detail")

            process.start = start
        return process

    monkeypatch.setattr(models._context, "Process", refuse_once)
    models.start()
    try:
        ready(models, 1)
        assert models.extract(notice()).events
    finally:
        models.stop()
    assert len(connections) == 2 and all(connection.closed for connection in connections)
    assert "did not start" in caplog.text and "private-detail" not in caplog.text
