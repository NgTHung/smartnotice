"""Verify local feed boundaries with synthetic MIME and mocked HTTP."""

import httpx
import pytest
from smartnotice.app.contracts import WebInput
from smartnotice.app.watchers import WebWatcher, mail_snapshots, submit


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
