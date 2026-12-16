"""Verify local feed boundaries with synthetic MIME and mocked HTTP."""

import httpx
import pytest
from smartnotice.app.watchers import WebWatcher, mail_snapshots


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
