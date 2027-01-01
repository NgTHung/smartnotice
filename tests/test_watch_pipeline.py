"""Exercise both watcher inputs with synthetic notices, without a network."""

from datetime import date
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from smartnotice.agent.messages import prepare_upload
from smartnotice.agent.state import AgentState
from smartnotice.app import watch_client
from smartnotice.app.api import create_app
from smartnotice.app.bamibert import _annotation
from smartnotice.app.decisions import predictor_from_env
from smartnotice.app.extraction import run_extractor
from smartnotice.app.web_feed import WebFeed, _FeedCollector
from smartnotice.collectors.sources import SOURCES
from test_page_input import NAME, Site, article, bearer

MAIL = """From: Test <sender@example.org>
To: Recipient <recipient@example.org>
Message-ID: <fixture@example.org>
Content-Type: text/plain; charset=utf-8

Nộp hồ sơ học bổng K24 trước 30/12/2026
""".encode()


def test_watcher_must_not_fall_back_to_rules():
    with pytest.raises(ValueError, match="APPLICABILITY_MODEL"):
        create_app(watcher=object())
    client = TestClient(create_app())
    mail = prepare_upload(MAIL, b"test")
    url = "/v1/watchers/mail/import"
    assert client.post(url, json=mail.model_dump(mode="json")).status_code == 401
    client.headers.update(bearer(client))
    assert client.post(url, json=mail.model_dump(mode="json")).json()["code"] == "model_unavailable"
    assert (
        client.post(url, json=mail.model_dump(mode="json") | {"filter_version": -1}).status_code
        == 422
    )


def test_school_and_mail_reach_same_task_list(tmp_path, monkeypatch):
    pytest.importorskip("lightgbm")
    from applicability_fixture import make_package

    monkeypatch.setenv("SMARTNOTICE_APPLICABILITY_MODEL", str(make_package(tmp_path)))
    monkeypatch.setattr(_FeedCollector, "_pause", lambda *_: None)
    site = Site()
    feed = WebFeed(httpx.Client(transport=httpx.MockTransport(site.respond)), {NAME: SOURCES[NAME]})
    calls = []

    def fixture(notice):
        calls.append(notice.source_type)
        assert "sender@example.org" not in notice.text

        def span(text, label):
            start = notice.text.index(text)
            return dict(start=start, end=start + len(text), text=text, label=label)

        day = "28" if "28/12" in notice.text else "30"
        args = [
            dict(**span("K24", "AUDIENCE"), role="AUDIENCE"),
            dict(
                **span(day + "/12/2026", "TIME"),
                role="DEADLINE",
                date="2026-12-" + day,
                inferred_year=False,
            ),
        ]
        return _annotation(
            notice, dict(events=[dict(action=span("Nộp hồ sơ học bổng", "ACTION"), arguments=args)])
        ).model_copy(update={"annotator_id": "bamibert-local"})

    watcher = SimpleNamespace(extract=lambda notice: run_extractor(fixture, notice))
    client = TestClient(create_app(watcher=watcher, schools=feed, predict=predictor_from_env()))
    client.headers.update(bearer(client))
    feed.poll(NAME)
    seen = {}
    assert watch_client.poll_school(client, NAME, seen) == {"changed": 1}
    assert not watch_client.poll_school(client, NAME, seen)
    assert watch_client.poll_school(client, NAME, {}) == {"unchanged": 1}
    site.pages["/bai-viet/a"] = article("Nộp hồ sơ học bổng | K24 | Hạn 28/12/2026")
    feed.poll(NAME)
    assert watch_client.poll_school(client, NAME, seen) == {"changed": 1}
    folder = tmp_path / "approved"
    folder.mkdir()
    (folder / "sample.eml").write_bytes(MAIL)
    path = tmp_path / "agent.json"
    AgentState(connector="folder", target=str(folder), since=date(2020, 1, 1)).save(path)
    monkeypatch.setattr(
        watch_client, "open_store", lambda: SimpleNamespace(stream_key=lambda: b"test")
    )
    with pytest.raises(ValueError):
        watch_client.poll_mail(client, path, "other")
    assert watch_client.poll_mail(client, path, str(folder)) == {"sent": 1}
    assert not watch_client.poll_mail(client, path, str(folder))
    assert not AgentState.load(path).finished
    assert calls == ["web", "web", "email"]
    tasks = client.get("/v1/timeline").json()["events"]
    assert sorted(t["due"] for t in tasks) == ["2026-12-28", "2026-12-30"]
    for task in tasks:
        detail = client.get("/v1/events/" + task["id"]).json()["task"]
        assert detail["extractor"] == "bamibert-local"
        assert "lightgbm" in {
            detail["decision"]["provider"],
            (detail["prediction"] or {}).get("provider"),
        }


def test_approved_gmail_retries_and_only_sends_filtered_text(tmp_path, monkeypatch):
    from test_mail_agent import FakeImap, gmail

    path = tmp_path / "agent.json"
    AgentState(connector="gmail", target="SmartNotice", since=date(2026, 12, 1)).save(path)
    monkeypatch.setattr(
        watch_client, "open_store", lambda: SimpleNamespace(stream_key=lambda: b"test")
    )
    requests = []

    def respond(request):
        requests.append(request)
        assert request.url.path == "/v1/watchers/mail/import"
        assert b"sender@example.org" not in request.content and b"Message-ID" not in request.content
        return httpx.Response(503 if len(requests) == 1 else 200, json={})

    client = httpx.Client(base_url="http://testserver", transport=httpx.MockTransport(respond))
    with FakeImap({"SmartNotice": [(5, MAIL)], "INBOX": [(1, MAIL)]}) as server:
        monkeypatch.setattr(
            watch_client, "connected_source", lambda state, store: gmail(server, state.target)
        )
        with pytest.raises(httpx.HTTPStatusError):
            watch_client.poll_mail(client, path, "SmartNotice")
        assert not AgentState.load(path).finished
        assert watch_client.poll_mail(client, path, "SmartNotice") == {"sent": 1}
        assert not watch_client.poll_mail(client, path, "SmartNotice")
    assert len(requests) == 2
    assert not AgentState.load(path).finished
