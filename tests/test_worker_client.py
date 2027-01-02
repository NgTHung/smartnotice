"""Exercise worker routing with invented notices and mocked HTTP only."""

import asyncio
import base64
import json
import logging
from contextlib import contextmanager
from datetime import date

import httpx
import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app import api as service
from smartnotice.app import bamibert
from smartnotice.app.clients import ClientLimit
from smartnotice.app.contracts import MailUpload
from smartnotice.app.errors import AgentRevoked
from smartnotice.app.extraction import prepare_mail
from smartnotice.modeling.event_extractor import build_payload

WORKER = "http://100.64.0.1:8100"
WORKER_TOKEN = "fake-worker-token"
SPACE_TOKEN = "fake-space-token"
TEXT = "Nộp hồ sơ ngày 25/12 qua Cổng đào tạo."
LONG_TEXT = TEXT + "\n" + "a" * (12001 - len(TEXT) - 1)


def _events(text):
    def span(value, label, **fields):
        start = text.index(value)
        return dict(text=value, start=start, end=start + len(value), label=label, **fields)

    channel = "Phòng đào tạo" if "Phòng đào tạo" in text else "Cổng đào tạo"
    return [
        {
            "action": span("Nộp hồ sơ", "ACTION"),
            "arguments": [
                span("25/12", "TIME", role="DEADLINE", date="2026-12-25", inferred_year=True),
                span(channel, "CHANNEL", role="CHANNEL"),
            ],
        }
    ]


def _valid_worker(request):
    return httpx.Response(200, json={"events": _events(json.loads(request.content)["text"])})


def _offline_worker(request):
    raise httpx.ConnectError("invented private error text", request=request)


@pytest.fixture
def upstreams(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_WORKER_URL", f"  {WORKER}/  ")
    monkeypatch.setenv("SMARTNOTICE_WORKER_TOKEN", f"  {WORKER_TOKEN}  ")
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", f"  {SPACE_TOKEN}  ")
    worker_calls, space_calls, kwargs = [], [], []
    worker_reply = _valid_worker
    space_post = None
    space_result = None
    space_text = ""

    def worker(request):
        worker_calls.append(request)
        assert request.method == "POST"
        assert request.url == f"{WORKER}/v1/extract"
        assert request.headers["Authorization"] == f"Bearer {WORKER_TOKEN}"
        assert set(json.loads(request.content)) == {"text", "reference_date"}
        return worker_reply(request)

    def space(request):
        nonlocal space_text
        space_calls.append(request)
        assert request.headers["Authorization"] == f"Bearer {SPACE_TOKEN}"
        assert WORKER_TOKEN not in request.content.decode()
        if request.method == "POST":
            space_text, _ = json.loads(request.content)["data"]
            if space_post is not None:
                return httpx.Response(200, text=space_post)
            return httpx.Response(200, json={"event_id": "fake-event"})
        if space_result is not None:
            return httpx.Response(200, text=space_result)
        data = json.dumps([{"events": _events(space_text)}])
        return httpx.Response(200, text=f"event: complete\ndata: {data}\n\n")

    def serve(request):
        if request.url.host == "100.64.0.1":
            return worker(request)
        assert request.url.host == "phattruong344-smartnotice.hf.space"
        return space(request)

    def mock_client(constructor):
        def client(**options):
            kwargs.append(options)
            return constructor(transport=httpx.MockTransport(serve), **options)

        return client

    def configure(reply, *, post=None, result=None):
        nonlocal worker_reply, space_post, space_result
        worker_reply, space_post, space_result = reply, post, result

    monkeypatch.setattr(bamibert.httpx, "Client", mock_client(httpx.Client))
    monkeypatch.setattr(bamibert.httpx, "AsyncClient", mock_client(httpx.AsyncClient))
    return configure, worker_calls, space_calls, kwargs


@pytest.fixture
def client():
    with _demo() as client:
        yield client


@contextmanager
def _demo(**options):
    with TestClient(service.create_app(**options)) as client:
        session = client.post("/v1/demo", json={"empty": True})
        assert session.status_code == 201
        client.headers["Authorization"] = "Bearer " + session.json()["token"]
        yield client


def _post(client, *, text=TEXT, stream="course", reference_date="2026-12-01"):
    return client.post(
        "/v1/notices",
        json=dict(
            kind="web", stream=stream, text=text, reference_date=reference_date, use_bamibert=True
        ),
    )


def test_the_worker_answers_first(client, upstreams, caplog):
    _, worker, space, options = upstreams
    with caplog.at_level(logging.INFO, logger="uvicorn.error.bamibert"):
        (task,) = expand(client, _post(client))["events"]
    assert task["extractor"] == "bamibert-space"
    assert json.loads(worker[0].content) == {"text": TEXT, "reference_date": "2026-12-01"}
    assert len(worker) == 1 and not space
    assert options[0]["timeout"] == httpx.Timeout(30, connect=3)
    assert options[0]["trust_env"] is False
    assert any(record.message == "bamibert: worker answered" for record in caplog.records)


def test_worker_and_space_receive_only_mail_text_and_date(upstreams):
    _, worker, space, _ = upstreams
    notice = prepare_mail(
        MailUpload(
            text=TEXT,
            redaction_count=2,
            reference_date=date(2026, 12, 1),
            stream="a" * 32,
            parser_warnings=["malformed_message_id"],
            filter_version=3,
        )
    )
    assert notice.source_type == "email"
    for extract in (bamibert.extract_worker, bamibert.extract_bamibert):
        (event,) = extract(notice).events
        assert event.arguments
    assert len(worker) == 1 and [request.method for request in space] == ["POST", "GET"]
    assert json.loads(worker[0].content) == {"text": TEXT, "reference_date": "2026-12-01"}
    assert json.loads(space[0].content) == {"data": [TEXT, "2026-12-01"]}


def test_a_mime_notice_stays_local_unless_the_request_asks_for_bamibert(client, upstreams):
    _, worker, space, _ = upstreams
    raw = "Content-Type: text/plain; charset=utf-8\r\n\r\nNộp hồ sơ | K24".encode()
    mail = dict(kind="email", stream="test", eml=base64.b64encode(raw).decode(), consent_ref="test")
    response = client.post("/v1/notices", json=mail)
    assert response.status_code == 200
    assert not worker and not space


def test_a_single_mail_reaches_the_worker_redacted_and_is_added_once(client, upstreams):
    _, worker, space, _ = upstreams
    raw = (
        "From: Demo Person <person@example.invalid>\r\n"
        "Date: Tue, 01 Dec 2026 08:00:00 +0700\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\n"
        f"{TEXT}\r\nLiên hệ person@example.invalid"
    ).encode()
    mail = dict(
        kind="email",
        eml=base64.b64encode(raw).decode(),
        consent_ref="dashboard",
        use_bamibert=True,
    )
    (task,) = expand(client, client.post("/v1/notices", json=mail))["events"]
    assert (task["source"], task["reference_date"]) == ("email", "2026-12-01")
    sent = json.loads(worker[0].content)
    assert TEXT in sent["text"] and "person@example.invalid" not in sent["text"]
    assert client.post("/v1/notices", json=mail).json()["changed"] == []
    assert len(worker) == 1 and not space


def test_no_task_needs_no_second_opinion(client, upstreams):
    configure, worker, space, _ = upstreams
    configure(lambda request: httpx.Response(200, json={"events": []}))
    response = _post(client, reference_date=None)
    assert response.status_code == 422 and response.json()["code"] == "no_events"
    assert json.loads(worker[0].content)["reference_date"] is None
    assert len(worker) == 1 and not space


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ReadTimeout,
        httpx.RemoteProtocolError,
        302,
        401,
        422,
        500,
        503,
        "<html>Unavailable</html>",
        pytest.param('{"events":[],"score":NaN}', id="non-json-nan"),
        pytest.param("[" * 10000 + "0" + "]" * 10000, id="deeply-nested-json"),
        [],
        {},
        {"events": {}},
    ],
)
def test_an_unavailable_worker_is_replaced(client, upstreams, caplog, failure):
    configure, worker, space, _ = upstreams

    def fail(request):
        if isinstance(failure, type):
            raise failure("invented private error text", request=request)
        if isinstance(failure, int):
            return httpx.Response(failure, headers={"Location": "http://redirect.invalid"})
        if isinstance(failure, str):
            return httpx.Response(200, text=failure)
        return httpx.Response(200, json=failure)

    configure(fail)
    with caplog.at_level(logging.INFO, logger="uvicorn.error.bamibert"):
        response = _post(client)
    assert response.status_code == 200
    assert len(worker) == 1 and [r.method for r in space] == ["POST", "GET"]
    messages = [
        record.message for record in caplog.records if record.name == "uvicorn.error.bamibert"
    ]
    assert len(messages) == 2
    if isinstance(failure, type):
        assert messages[0] == f"bamibert: worker unavailable ({failure.__name__})"
    elif isinstance(failure, int):
        assert messages[0] == f"bamibert: worker unavailable ({failure})"
    else:
        assert messages[0].startswith("bamibert: worker unavailable (")
    assert messages[1] == "bamibert: space answered"
    for private in (TEXT, WORKER, WORKER_TOKEN, SPACE_TOKEN, "invented private error text"):
        assert all(private not in message for message in messages)


def test_worker_response_deadline_includes_headers_and_all_chunks(client, upstreams, monkeypatch):
    configure, worker, space, _ = upstreams
    now, drained = 100, False
    monkeypatch.setattr(bamibert, "monotonic", lambda: now)

    class SlowAnswer(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal now, drained
            now += 10
            yield b'{"events":'
            now += 10
            yield b"[]}"
            drained = True

    def slow(request):
        nonlocal now
        now += 11
        return httpx.Response(200, stream=SlowAnswer())

    configure(slow)
    response = _post(client)
    assert not drained
    assert response.status_code == 200
    assert len(worker) == 1 and [request.method for request in space] == ["POST", "GET"]


def test_the_worker_deadline_cancels_a_stalled_read(client, upstreams, monkeypatch):
    configure, worker, space, _ = upstreams
    closed = False
    monkeypatch.setattr(bamibert, "_WORKER_ANSWER_SECONDS", 0.05)

    class StalledAnswer(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"events":'
            await asyncio.sleep(0.25)
            yield b"[]}"

        async def aclose(self):
            nonlocal closed
            closed = True

    configure(lambda request: httpx.Response(200, stream=StalledAnswer()))
    assert _post(client).status_code == 200
    assert closed and len(worker) == 1
    assert [request.method for request in space] == ["POST", "GET"]


def test_oversized_worker_response_falls_back(client, upstreams, monkeypatch):
    configure, worker, space, _ = upstreams
    monkeypatch.setattr(bamibert, "_MAX_WORKER_RESPONSE_BYTES", 32, raising=False)
    configure(lambda request: httpx.Response(200, content=b'{"events":[]}' + b" " * 32))
    assert _post(client).status_code == 200
    assert len(worker) == 1 and [request.method for request in space] == ["POST", "GET"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("date", "2099-01-01"),
        ("date", 20261225),
        ("inferred_year", True),
        ("inferred_year", 0),
        ("inferred_year", "false"),
    ],
)
def test_wrong_time_metadata_is_not_retried(client, upstreams, field, value):
    configure, worker, space, _ = upstreams
    text = TEXT.replace("25/12", "25/12/2026")
    events = _events(text)
    argument = events[0]["arguments"][0]
    argument.update(text="25/12/2026", end=argument["end"] + 5, inferred_year=False)
    argument[field] = value
    configure(lambda request: httpx.Response(200, json={"events": events}))
    response = _post(client, text=text)
    assert response.status_code == 502 and response.json()["code"] == "model_invalid_output"
    assert len(worker) == 1 and not space


@pytest.mark.parametrize(
    ("value", "day", "due"),
    [("trước 17h00 ngày 25/12/2026", None, "2026-12-25"), ("sau 25/12/2026", "2026-12-25", None)],
)
def test_the_service_reads_dates_itself_when_one_side_has_none(client, upstreams, value, day, due):
    # The Space and an older worker can lack a date form that this version reads.
    configure, worker, space, _ = upstreams
    text = f"Nộp hồ sơ {value} qua Cổng đào tạo."
    events = _events(text.replace(value, "25/12"))
    start = text.index(value)
    events[0]["arguments"] = [
        dict(text=value, start=start, end=start + len(value), label="TIME", role="DEADLINE")
        | {"date": day, "inferred_year": False}
    ]
    configure(lambda request: httpx.Response(200, json={"events": events}))
    (task,) = expand(client, _post(client, text=text))["events"]
    assert task["due"] == due
    assert len(worker) == 1 and not space


def test_non_list_arguments_are_not_retried(client, upstreams):
    configure, worker, space, _ = upstreams
    events = _events(TEXT)
    events[0]["arguments"] = {}
    configure(lambda request: httpx.Response(200, json={"events": events}))
    response = _post(client)
    assert response.status_code == 502 and response.json()["code"] == "model_invalid_output"
    assert len(worker) == 1 and not space


def test_wrong_offsets_are_not_retried(client, upstreams):
    configure, worker, space, _ = upstreams
    events = _events(TEXT)
    events[0]["action"]["end"] += 1
    configure(lambda request: httpx.Response(200, json={"events": events}))
    response = _post(client)
    assert response.status_code == 502 and response.json()["code"] == "model_invalid_output"
    assert len(worker) == 1 and not space


def test_worker_calls_use_no_space_quota(client, upstreams, monkeypatch):
    _, worker, space, _ = upstreams
    monkeypatch.setattr(service, "REMOTE_IMPORTS_PER_CLIENT", 1)
    for stream in ("one", "two", "three"):
        assert _post(client, stream=stream).status_code == 200
    assert len(worker) == 3 and not space


def test_fallbacks_use_space_quota(upstreams, monkeypatch):
    configure, worker, space, _ = upstreams
    configure(_offline_worker)
    monkeypatch.setattr(service, "REMOTE_IMPORTS_PER_CLIENT", 1)
    with _demo(clients=ClientLimit(submissions=2)) as client:
        assert _post(client).status_code == 200
        limited = _post(client, stream="second")
        assert limited.status_code == 429 and "for this client" in limited.json()["detail"]
        assert int(limited.headers["retry-after"]) > 0
        local = client.post(
            "/v1/notices", json=dict(kind="web", stream="local", text="Nộp hồ sơ | K24")
        )
        assert local.status_code == 429
    assert len(worker) == 2 and [r.method for r in space] == ["POST", "GET"]


def test_a_worker_alone_reports_an_outage(client, upstreams, monkeypatch):
    configure, worker, space, _ = upstreams
    configure(_offline_worker)
    monkeypatch.delenv("SMARTNOTICE_HF_TOKEN")
    assert client.get("/v1/timeline").json()["bamibert_available"]
    response = _post(client)
    assert response.status_code == 503 and response.json()["code"] == "model_unavailable"
    assert len(worker) == 1 and not space


def test_a_long_text_waits_for_the_worker(client, upstreams, monkeypatch):
    configure, worker, space, _ = upstreams
    configure(_offline_worker)
    monkeypatch.setattr(service, "REMOTE_IMPORTS_PER_CLIENT", 1)
    response = _post(client, text=LONG_TEXT)
    assert response.status_code == 503 and response.json()["code"] == "model_unavailable"
    assert len(worker) == 1 and not space
    assert _post(client, stream="short").status_code == 200
    assert [r.method for r in space] == ["POST", "GET"]


def test_a_long_text_reaches_the_worker(client, upstreams):
    _, worker, space, _ = upstreams
    assert _post(client, text=LONG_TEXT).status_code == 200
    assert len(json.loads(worker[0].content)["text"]) == 12001
    assert len(worker) == 1 and not space


def test_a_revision_from_the_other_host_keeps_the_task(client, upstreams):
    configure, worker, space, _ = upstreams
    (original,) = expand(client, _post(client))["events"]
    correction = client.patch(
        f"/v1/events/{original['id']}", json={"version": original["version"], "due": "2026-12-24"}
    )
    assert correction.status_code == 200
    configure(_offline_worker)
    revised = _post(client, text=TEXT.replace("Cổng đào tạo", "Phòng đào tạo"))
    (task,) = expand(client, revised)["events"]
    assert task["id"] == original["id"] and task["extractor"] == "bamibert-space"
    assert task["channel"] == ["Phòng đào tạo"] and task["due"] == "2026-12-24"
    assert len(worker) == 2 and [r.method for r in space] == ["POST", "GET"]


def test_a_date_with_two_roles_keeps_the_deadline_for_review(client, upstreams):
    configure, *_ = upstreams

    def reply(*roles):
        def respond(request):
            text = json.loads(request.content)["text"]
            start = text.index("/12/2026") - 2
            action, day = (0, len("Nộp hồ sơ"), "ACTION"), (start, start + 10, "TIME")
            links = {(action, day, role) for role in roles}
            return httpx.Response(200, json=build_payload(text, None, {action, day}, links))

        return respond

    configure(reply("DEADLINE"))
    (original,) = expand(client, _post(client, text="Nộp hồ sơ trước 30/12/2026."))["events"]
    assert original["due"] == "2026-12-30" and not original["extraction_review"]
    configure(reply("DEADLINE", "START"))
    revised = _post(client, text="Nộp hồ sơ từ 31/12/2026.")
    (task,) = expand(client, revised)["events"]
    assert (task["id"], task["due"], task["start"]) == (original["id"], "2026-12-30", None)
    assert task["extraction_review"] and set(task["review_dates"]) == {"due", "start"}
    assert "removed" not in task["attention"]


@pytest.mark.parametrize(
    ("unset", "hosts", "limit"),
    [
        ((), ["worker", "space"], 16000),
        (("SMARTNOTICE_HF_TOKEN",), ["worker"], 16000),
        (("SMARTNOTICE_WORKER_URL", "SMARTNOTICE_WORKER_TOKEN"), ["space"], 12000),
        (
            ("SMARTNOTICE_WORKER_URL", "SMARTNOTICE_WORKER_TOKEN", "SMARTNOTICE_HF_TOKEN"),
            [],
            None,
        ),
    ],
)
def test_the_board_names_the_hosts_that_can_receive_text(
    client, upstreams, monkeypatch, unset, hosts, limit
):
    for variable in unset:
        monkeypatch.delenv(variable)
    board = client.get("/v1/timeline").json()
    assert (board["bamibert_hosts"], board["bamibert_text_limit"]) == (hosts, limit)
    assert board["bamibert_available"] is bool(hosts)


def test_space_refusal_after_worker_failure_reports_unavailability(client, upstreams):
    configure, worker, space, _ = upstreams
    configure(_offline_worker, result="event: error\ndata: null\n\n")
    response = _post(client)
    assert response.status_code == 503 and response.json()["code"] == "model_unavailable"
    assert "Retry" in response.json()["detail"]
    assert len(worker) == 1 and [r.method for r in space] == ["POST", "GET"]


@pytest.mark.parametrize(
    "post,data",
    [
        pytest.param("<html>Unavailable</html>", None, id="space-html"),
        pytest.param("{}", None, id="space-missing-event-id"),
        pytest.param('{"event_id":42}', None, id="space-invalid-event-id"),
        pytest.param(None, "broken", id="space-malformed-stream-json"),
        pytest.param(None, "[[]]", id="space-non-object-payload"),
        pytest.param(None, "[{}]", id="space-missing-events"),
        pytest.param(None, '[{"events":null}]', id="space-non-list-events"),
        pytest.param(None, '[{"events":[],"score":NaN}]', id="space-non-json-nan"),
    ],
)
def test_a_malformed_space_answer_reports_an_outage(client, upstreams, post, data):
    configure, worker, space, _ = upstreams
    result = f"event: complete\ndata: {data}\n\n" if data is not None else None
    configure(lambda request: httpx.Response(503), post=post, result=result)
    response = _post(client)
    assert response.status_code == 503 and response.json()["code"] == "model_unavailable"
    assert "Retry" in response.json()["detail"]
    assert len(worker) == 1
    assert [r.method for r in space] == (["POST"] if post is not None else ["POST", "GET"])


def test_wrong_space_offsets_report_invalid_output(client, upstreams):
    configure, worker, space, _ = upstreams
    events = _events(TEXT)
    events[0]["action"]["end"] += 1
    data = json.dumps([{"events": events}])
    configure(_offline_worker, result=f"event: complete\ndata: {data}\n\n")
    response = _post(client)
    assert response.status_code == 502 and response.json()["code"] == "model_invalid_output"
    assert len(worker) == 1 and [r.method for r in space] == ["POST", "GET"]


@pytest.mark.parametrize(
    "url,token,variable",
    [
        ("ftp://private.invalid", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL"),
        *[
            (f"http://private.invalid:{port}", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL")
            for port in (-1, 0, 65536, 99999)
        ],
        ("http:///private", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL"),
        ("https://fake:fake@private.invalid", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL"),
        (f"{WORKER}?private=placeholder", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL"),
        (f"{WORKER}#private-placeholder", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL"),
        (WORKER, "  ", "SMARTNOTICE_WORKER_TOKEN"),
        ("  ", WORKER_TOKEN, "SMARTNOTICE_WORKER_URL"),
        (WORKER, "invented-é", "SMARTNOTICE_WORKER_TOKEN"),
    ],
)
def test_startup_rejects_invalid_worker_settings(monkeypatch, url, token, variable):
    monkeypatch.delenv("SMARTNOTICE_REQUIRE_LOGIN", raising=False)
    monkeypatch.setenv("SMARTNOTICE_WORKER_URL", url)
    monkeypatch.setenv("SMARTNOTICE_WORKER_TOKEN", token)

    def open_database():
        pytest.fail("startup used the database before checking worker settings")

    monkeypatch.setattr(service, "open_from_env", open_database)
    with pytest.raises(ValueError, match=variable) as invalid:
        service.__getattr__("app")
    assert all(value.strip() not in str(invalid.value) for value in (url, token) if value.strip())


@pytest.mark.parametrize("phase", ["worker", "space", "space_result"])
def test_agent_authorization_is_checked_at_each_provider_request(upstreams, phase):
    _, worker, space, _ = upstreams
    notice = prepare_mail(
        MailUpload(
            text=TEXT,
            redaction_count=0,
            reference_date=date(2026, 12, 1),
            stream="mail",
            parser_warnings=[],
            filter_version=4,
        )
    )

    def authorize():
        if phase != "space_result" or space:
            raise AgentRevoked("Pair this computer again")

    extract = bamibert.extract_worker if phase == "worker" else bamibert.extract_bamibert
    with pytest.raises(AgentRevoked):
        extract(notice, authorize=authorize)
    assert not worker
    assert [item.method for item in space] == (["POST"] if phase == "space_result" else [])
