"""Verify local feed boundaries with synthetic MIME and mocked HTTP."""

import gzip
from collections import Counter

import httpx
import pytest
from smartnotice.app.contracts import WebInput
from smartnotice.app.watchers import WebWatcher, forward_mail, mail_snapshots, submit


def test_mail_threads_use_private_stable_keys(tmp_path):
    for i, header in enumerate(["Message-ID", "In-Reply-To"]):
        (tmp_path / f"{i}.eml").write_bytes(
            f"{header}: <root@example.invalid>\r\n\r\nTask | K24 | Channel {i}".encode()
        )
    first, second = mail_snapshots(tmp_path, "synthetic")
    assert first.stream == second.stream
    assert "example" not in first.stream
    with pytest.raises(ValueError):
        list(mail_snapshots(tmp_path, " "))


def write_mail(directory, *bodies):
    for index, body in enumerate(bodies):
        (directory / f"{index}.eml").write_bytes(
            f"Message-ID: <{index}@example.invalid>\r\n\r\n{body}".encode()
        )


def test_mail_counts_unusable_messages_and_reads_the_rest(tmp_path):
    write_mail(tmp_path, "", "x" * 525001, "Task | K24")
    skipped = Counter()
    items = list(mail_snapshots(tmp_path, "synthetic", skipped=skipped))
    assert len(items) == 1
    assert skipped == {"unreadable": 1, "too_large": 1}
    with pytest.raises(ValueError):
        list(mail_snapshots(tmp_path, "synthetic"))


def test_a_malformed_address_header_does_not_stop_the_mail_pass(tmp_path):
    write_mail(tmp_path, "Task | K24", "Other | K24")
    path = tmp_path / "0.eml"
    path.write_bytes(b"Cc: a@[1.2.3\r\n" + path.read_bytes())
    skipped = Counter()
    assert len(list(mail_snapshots(tmp_path, "synthetic", skipped=skipped))) == 1
    assert skipped == {"unreadable": 1}


def test_a_malformed_message_id_isolates_the_message(tmp_path):
    for index in range(2):
        (tmp_path / f"{index}.eml").write_bytes(
            f"Message-ID: <a@[1.2.3\r\n\r\nTask {index} | K24".encode()
        )
    first, second = mail_snapshots(tmp_path, "synthetic")
    assert first.stream != second.stream


def refuse(status, code):
    request = httpx.Request("POST", "http://web.invalid/v1/notices")
    response = httpx.Response(status, json={"code": code}, request=request)
    raise httpx.HTTPStatusError("refused", request=request, response=response)


@pytest.mark.parametrize(("status", "code"), [(422, "no_events"), (503, "extraction_timeout")])
def test_a_rejected_message_does_not_block_later_mail_or_repeat(tmp_path, status, code):
    write_mail(tmp_path, "No task here", "Task | K24")
    items = list(mail_snapshots(tmp_path, "synthetic"))
    tried, rejected = [], set()

    def send(item):
        tried.append(item)
        if item == items[0]:
            refuse(status, code)

    assert forward_mail(items, send, rejected) == {code: 1, "sent": 1}
    assert forward_mail(items, send, rejected) == {"sent": 1}
    assert tried == [items[0], items[1], items[1]]


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "session_required"), (409, "session_full"), (503, "model_unavailable")],
)
def test_a_service_failure_stops_the_mail_pass(tmp_path, status, code):
    write_mail(tmp_path, "Task | K24", "Other | K24")
    tried, rejected = [], set()

    def send(item):
        tried.append(item)
        refuse(status, code)

    with pytest.raises(httpx.HTTPStatusError):
        forward_mail(mail_snapshots(tmp_path, "synthetic"), send, rejected)
    assert len(tried) == 1 and not rejected


def test_submit_waits_for_a_busy_service_and_resends_the_same_item(monkeypatch):
    delays, bodies = [], []
    monkeypatch.setattr("smartnotice.app.watchers.time.sleep", delays.append)

    def respond(request):
        bodies.append(request.content)
        if len(bodies) < 3:
            return httpx.Response(503, headers={"Retry-After": "7"}, json={"code": "busy"})
        return httpx.Response(200, json={})

    item = WebInput(kind="web", stream="test", text="Test | K24")
    transport = httpx.MockTransport(respond)
    with httpx.Client(transport=transport, base_url="http://web.invalid") as client:
        submit(client, item)
    assert delays == [7, 7]
    assert len(bodies) == 3 and len(set(bodies)) == 1


def test_submit_retries_a_plain_text_503(monkeypatch):
    # Uvicorn sends this body when it reaches its connection limit.
    monkeypatch.setattr("smartnotice.app.watchers.time.sleep", lambda _: None)
    replies = [httpx.Response(503, text="Service Unavailable"), httpx.Response(200, json={})]
    transport = httpx.MockTransport(lambda request: replies.pop(0))
    item = WebInput(kind="web", stream="test", text="Test | K24")
    with httpx.Client(transport=transport, base_url="http://web.invalid") as client:
        submit(client, item)
    assert not replies


def test_submit_does_not_retry_other_plain_text_errors(monkeypatch):
    monkeypatch.setattr("smartnotice.app.watchers.time.sleep", lambda _: None)
    replies = [httpx.Response(502, text="Bad Gateway")]
    transport = httpx.MockTransport(lambda request: replies.pop(0))
    item = WebInput(kind="web", stream="test", text="Test | K24")
    with httpx.Client(transport=transport, base_url="http://web.invalid") as client:
        with pytest.raises(httpx.HTTPStatusError):
            submit(client, item)


@pytest.mark.parametrize(
    ("status", "code", "attempts"),
    [(503, "busy", 4), (503, "model_unavailable", 1), (422, "no_events", 1)],
)
def test_submit_stops_on_permanent_or_repeated_failures(monkeypatch, status, code, attempts):
    monkeypatch.setattr("smartnotice.app.watchers.time.sleep", lambda _: None)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, json={"code": code})

    item = WebInput(kind="web", stream="test", text="Test | K24")
    transport = httpx.MockTransport(respond)
    with httpx.Client(transport=transport, base_url="http://web.invalid") as client:
        with pytest.raises(httpx.HTTPStatusError):
            submit(client, item, attempts=4)
    assert len(calls) == attempts


def test_watcher_applies_robots_selector_and_origin(monkeypatch):
    monkeypatch.setattr("smartnotice.collectors.web.time.sleep", lambda _: None)
    hits = []

    def respond(request):
        hits.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked")
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "https://other.invalid/private"})
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<nav>Header</nav><article>Test | K24</article>",
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        root = "https://web.invalid"
        assert WebWatcher(client, root + "/notice", "article").snapshot().text == "Test | K24"
        with pytest.raises(ValueError, match="disallows"):
            WebWatcher(client, root + "/blocked", "article").snapshot()
        with pytest.raises(ValueError, match="origin"):
            WebWatcher(client, root + "/redirect", "article").snapshot()
        assert hits == ["/robots.txt", "/notice", "/robots.txt", "/robots.txt", "/redirect"]


def test_watcher_rejects_an_invalid_url_at_construction():
    with httpx.Client() as client:
        with pytest.raises(ValueError):
            WebWatcher(client, "ftp://web.invalid/notice", "article")


def test_watcher_reads_compressed_vietnamese_pages(monkeypatch):
    monkeypatch.setattr("smartnotice.collectors.web.time.sleep", lambda _: None)
    page = "<article>Nộp hồ sơ học bổng trước ngày 23/12/2026.</article>"

    def respond(request):
        body = "User-agent: *\nAllow: /" if request.url.path == "/robots.txt" else page
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8", "content-encoding": "gzip"},
            stream=httpx.ByteStream(gzip.compress(body.encode())),
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        snapshot = WebWatcher(client, "https://web.invalid/notice", "article").snapshot()
    assert snapshot.text == "Nộp hồ sơ học bổng trước ngày 23/12/2026."


def test_watcher_accepts_an_explicit_default_port(monkeypatch):
    monkeypatch.setattr("smartnotice.collectors.web.time.sleep", lambda _: None)

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://web.invalid:443/new"})
        return httpx.Response(
            200, headers={"content-type": "text/html"}, text="<article>Test</article>"
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert WebWatcher(client, "https://web.invalid/old", "article").snapshot().text == "Test"
