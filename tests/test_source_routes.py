"""Check the school notice routes with synthetic pages and mocked HTTP."""

import threading
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient
from smartnotice.app import web_feed
from smartnotice.app.api import create_app
from smartnotice.app.web_feed import WebFeed
from smartnotice.collectors.sources import SOURCES

NAME = "uit-student"
OTHER = "ueh-student"
BODY = "Sinh viên nộp hồ sơ trước 30/12/2026."


def school(request):
    """Serve one UIT notice; every other site is down."""
    if request.url.host != "ctsv.uit.edu.vn":
        raise httpx.ConnectError("down")
    if request.url.path == "/robots.txt":
        return httpx.Response(404)
    title = "Thông báo học bổng của a@b.vn"
    if "/bai-viet/" not in request.url.path:
        page = f'<div id="content"><a href="/bai-viet/a">{title}</a></div>'
    else:
        page = (
            f'<h1 id="page-title">{title}</h1><article><div class="submitted">22/12/2026</div>'
            f'<div class="field-name-body"><p>{BODY}</p></div></article>'
        )
    return httpx.Response(200, html=page)


def build(respond=school, names=(NAME, OTHER)):
    client = httpx.Client(transport=httpx.MockTransport(respond))
    return WebFeed(client, {name: SOURCES[name] for name in names})


def settle(client):
    """Return the sources once every first poll has finished."""
    deadline = monotonic() + 10
    while monotonic() < deadline:
        sources = client.get("/v1/sources").json()
        if all(source["state"] != "starting" for source in sources):
            return sources
        sleep(0.02)
    pytest.fail("The feed did not finish its first poll")


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(web_feed._FeedCollector, "_pause", lambda *_: None)


def test_sources_and_notices_are_readable_without_a_session(fast):
    with TestClient(create_app(schools=build())) as client:
        uit, ueh = settle(client)
        assert uit.pop("last_success").endswith("Z")
        assert uit == {
            "id": NAME,
            "institution": "UIT",
            "listing_url": SOURCES[NAME].listing_url,
            "state": "ok",
            "code": None,
            "notices": 1,
            "skipped": {},
            "paused_until": None,
        }
        assert (ueh["id"], ueh["state"], ueh["code"]) == (OTHER, "error", "network_error")
        assert (ueh["last_success"], ueh["notices"]) == (None, 0)

        (notice,) = client.get(f"/v1/sources/{NAME}/notices").json()
        assert notice["id"].startswith("feed-")
        assert notice["url"] == "https://ctsv.uit.edu.vn/bai-viet/a"
        assert (notice["published"], notice["date_status"]) == ("2026-12-22", "unverified")
        assert (notice["revision"], notice["removed"], notice["warnings"]) == (1, False, [])
        assert notice["changed_at"] == notice["checked_at"]
        assert client.get(f"/v1/sources/{OTHER}/notices").json() == []


def test_a_client_sees_an_extension_announced_only_in_the_title(fast):
    extended = threading.Event()

    def respond(request):
        response = school(request)
        if not extended.is_set() or request.url.path == "/robots.txt":
            return response
        return httpx.Response(200, html=response.text.replace("Thông báo", "[GIA HẠN] Thông báo"))

    feed = build(respond, (NAME,))
    client = TestClient(create_app(schools=feed))  # No lifespan, so the test polls itself.
    feed.poll(NAME)
    (before,) = client.get(f"/v1/sources/{NAME}/notices").json()
    extended.set()
    feed.poll(NAME)
    (after,) = client.get(f"/v1/sources/{NAME}/notices").json()
    assert (before["id"], before["revision"]) == (after["id"], 1)
    assert after["title"].startswith("[GIA HẠN]") and after["revision"] == 2
    assert after["changed_at"] == after["checked_at"]


def test_responses_hold_no_article_text_and_redacted_titles(fast):
    with TestClient(create_app(schools=build())) as client:
        settle(client)
        response = client.get(f"/v1/sources/{NAME}/notices")
        assert "học bổng" in response.text
        assert BODY not in response.text and "a@b.vn" not in response.text
        assert "text" not in response.json()[0]


def test_public_notices_never_reach_the_extractor_or_a_session(fast):
    def extract(notice):
        pytest.fail("A public notice reached the extractor")

    with TestClient(create_app(extract=extract, schools=build())) as client:
        token = client.post("/v1/demo", json={"empty": True}).json()["token"]
        settle(client)
        board = client.get("/v1/timeline", headers={"Authorization": "Bearer " + token}).json()
        assert board["events"] == [] and board["last_change"] == 0


@pytest.mark.parametrize("name", ["unknown", OTHER, "UIT-STUDENT", "%2e%2e", "a" * 80])
def test_an_unknown_or_disabled_source_is_not_found(fast, name):
    with TestClient(create_app(schools=build(names=(NAME,)))) as client:
        response = client.get(f"/v1/sources/{name}/notices")
        assert (response.status_code, response.json()["code"]) == (404, "not_found")


def test_an_app_without_a_feed_lists_no_source():
    with TestClient(create_app()) as client:
        assert client.get("/v1/sources").json() == []
        assert client.get(f"/v1/sources/{NAME}/notices").status_code == 404


def test_the_app_starts_and_stops_the_feed_threads():
    def respond(request):
        return httpx.Response(200, text="User-agent: *\nCrawl-delay: 60")

    def running():
        return {thread.name for thread in threading.enumerate()} & set(SOURCES)

    app = create_app(schools=build(respond))
    assert not running()
    with TestClient(app) as client:
        assert running() == {NAME, OTHER}
        assert {source["state"] for source in client.get("/v1/sources").json()} == {"starting"}
        started = monotonic()
    assert monotonic() - started < 3
    assert not running()


def test_the_service_stays_responsive_while_a_site_hangs(fast):
    entered, release = threading.Event(), threading.Event()

    def respond(request):
        entered.set()
        release.wait(10)
        raise httpx.ReadTimeout("slow")

    with TestClient(create_app(schools=build(respond, (NAME,)))) as client:
        try:
            assert entered.wait(5)
            started = monotonic()
            assert client.get("/v1/sources").json()[0]["state"] == "starting"
            assert client.get(f"/v1/sources/{NAME}/notices").json() == []
            assert client.get("/health").status_code == 200
            assert monotonic() - started < 2
        finally:
            release.set()


@pytest.mark.parametrize("value", [None, "", " , "])
def test_no_source_is_polled_by_default(monkeypatch, value):
    monkeypatch.delenv("SMARTNOTICE_SOURCES", raising=False)
    if value is not None:
        monkeypatch.setenv("SMARTNOTICE_SOURCES", value)
    # An unused interval must not stop a deployment that follows no school.
    monkeypatch.setenv("SMARTNOTICE_POLL_MINUTES", "")
    assert WebFeed.from_env() is None


def test_configured_sources_keep_their_order_and_interval(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_SOURCES", f" {OTHER}, {NAME},{OTHER},")
    monkeypatch.setenv("SMARTNOTICE_POLL_MINUTES", "45")
    feed = WebFeed.from_env()
    assert list(feed.sources) == [OTHER, NAME]
    assert {source.interval for source in feed._feeds.values()} == {45 * 60}
    monkeypatch.setenv("SMARTNOTICE_POLL_MINUTES", "")
    assert {source.interval for source in WebFeed.from_env()._feeds.values()} == {30 * 60}
    monkeypatch.delenv("SMARTNOTICE_POLL_MINUTES")
    assert {source.interval for source in WebFeed.from_env()._feeds.values()} == {30 * 60}


@pytest.mark.parametrize("minutes", ["9", "1441", "-30", "30.5", "abc", "nan", "9" * 20])
def test_an_invalid_interval_names_the_variable_only(monkeypatch, minutes):
    monkeypatch.setenv("SMARTNOTICE_SOURCES", NAME)
    monkeypatch.setenv("SMARTNOTICE_POLL_MINUTES", minutes)
    with pytest.raises(ValueError, match="SMARTNOTICE_POLL_MINUTES must") as error:
        WebFeed.from_env()
    assert len(str(error.value)) < 200


def test_an_unknown_source_stops_the_start_without_echoing_it(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_SOURCES", f"{NAME},https://private.example")
    with pytest.raises(ValueError, match="SMARTNOTICE_SOURCES") as error:
        WebFeed.from_env()
    assert "private.example" not in str(error.value) and OTHER in str(error.value)
