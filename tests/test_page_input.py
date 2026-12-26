"""Check notices submitted by URL with synthetic pages and mocked HTTP."""

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
import pytest
from fastapi.testclient import TestClient
from smartnotice.app import web_feed
from smartnotice.app.api import create_app
from smartnotice.app.web_feed import WebFeed
from smartnotice.collectors.sources import SOURCES

NAME = "uit-student"
ROOT = "https://ctsv.uit.edu.vn"
URL = ROOT + "/bai-viet/a"
TITLE = "Thông báo học bổng"
BODY = "Nộp hồ sơ học bổng | K24 | Hạn 30/12/2026 | Moodle"


def article(body=BODY, title=TITLE):
    return (
        f'<h1 id="page-title">{title}</h1><article><div class="submitted">22/12/2026</div>'
        f'<div class="field-name-body"><p>{body}</p></div></article>'
    )


class Site:
    """Serve mutable pages by path and record every request."""

    def __init__(self):
        listing = f'<div id="content"><a href="/bai-viet/a">{TITLE}</a></div>'
        self.pages = {"/bai-viet/a": article(), "/loai-bai-viet/thong-bao-0": listing}
        self.calls = []

    def respond(self, request):
        path = request.url.raw_path.decode()
        self.calls.append(str(request.url))
        page = self.pages.get(path, 404)
        if isinstance(page, Exception):
            raise page
        if isinstance(page, int):
            return httpx.Response(page)
        if isinstance(page, httpx.Response):
            return page
        return httpx.Response(200, html=page)

    def reads(self, path="/bai-viet/a"):
        return self.calls.count(ROOT + path)


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def feed(site):
    client = httpx.Client(transport=httpx.MockTransport(site.respond))
    return WebFeed(client, {NAME: SOURCES[NAME]})


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(web_feed._FeedCollector, "_pause", lambda *_: None)


@pytest.fixture
def client(feed, fast):
    # Without the lifespan the feed does not poll by itself.
    return TestClient(create_app(schools=feed))


def bearer(client):
    token = client.post("/v1/sessions", json={}).json()["token"]
    return {"Authorization": "Bearer " + token}


def submit(client, url=URL, headers=None):
    body = {"kind": "url", "url": url}
    return client.post("/v1/notices", json=body, headers=headers or bearer(client))


def test_a_page_of_a_followed_source_creates_a_task(client):
    response = submit(client)
    assert response.status_code == 200, response.text
    (task,) = response.json()["events"]
    assert (task["action"], task["due"]) == ("Nộp hồ sơ học bổng", "2026-12-30")


def test_the_unverified_page_date_does_not_resolve_a_year(site, client):
    site.pages["/bai-viet/a"] = article(BODY.replace("/2026", ""))
    (task,) = submit(client).json()["events"]
    assert task["due"] is None


def test_the_notice_stays_in_the_workspace_that_submitted_it(client):
    mine, other = bearer(client), bearer(client)
    assert len(submit(client, headers=mine).json()["events"]) == 1
    assert client.get("/v1/timeline", headers=other).json()["events"] == []


def test_a_changed_page_revises_the_task(site, client, monkeypatch):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    headers = bearer(client)
    submit(client, headers=headers)
    assert len(submit(client, headers=headers).json()["changes"]) == 1
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    # The fragment and the default port name the same page.
    (task,) = submit(client, ROOT + ":443/bai-viet/a#top", headers).json()["events"]
    assert (task["due"], task["version"]) == ("2026-12-31", 2)


def test_a_redirected_address_names_the_same_notice(site, client):
    site.pages["/node/7"] = httpx.Response(301, headers={"Location": "/bai-viet/a"})
    headers = bearer(client)
    submit(client, headers=headers)
    board = submit(client, ROOT + "/node/7", headers).json()
    assert len(board["events"]) == len(board["changes"]) == 1


def test_a_recent_copy_saves_a_request(site, feed, client):
    submit(client)
    submit(client)
    assert site.reads() == 1
    feed.poll(NAME)
    assert site.reads() == 2


def test_a_page_read_by_the_poller_is_not_requested_again(site, feed, client):
    feed.poll(NAME)
    assert submit(client).status_code == 200
    assert site.reads() == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/bai-viet/a",
        "http://ctsv.uit.edu.vn/bai-viet/a",
        "https://ctsv.uit.edu.vn:8443/bai-viet/a",
        "https://ctsv.uit.edu.vn.example.org/bai-viet/a",
        "https://ctsv.uit.edu.vn@127.0.0.1/bai-viet/a",
        "https://user:secret@ctsv.uit.edu.vn/bai-viet/a",
        "https://dsa.ueh.edu.vn/hoc-bong/a",  # Known, but not enabled here.
        "http://127.0.0.1:8000/health",
        "http://[::1",
        "https://ctsv.uit.edu.vn:99999/a",
        "file:///etc/passwd",
        "bai-viet/a",
        ROOT + "/files/a.pdf",
        SOURCES[NAME].listing_url,
    ],
)
def test_any_other_address_is_refused_without_a_request(site, client, url):
    response = submit(client, url)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_input")
    assert url not in response.text and site.calls == []


def test_a_server_without_sources_refuses_every_address():
    response = submit(TestClient(create_app()))
    assert (response.status_code, response.json()["code"]) == (422, "invalid_input")


def test_a_submission_needs_a_session(site, client):
    response = submit(client, headers={"Authorization": "Bearer none"})
    assert response.status_code == 401 and site.calls == []


@pytest.mark.parametrize(
    "location", ["https://example.org/a", "http://127.0.0.1/a", "http://ctsv.uit.edu.vn/a"]
)
def test_a_redirect_cannot_leave_the_source(site, client, location):
    site.pages["/bai-viet/a"] = httpx.Response(302, headers={"Location": location})
    response = submit(client)
    assert (response.status_code, response.json()["code"]) == (422, "page_rejected")
    assert all(call.startswith(ROOT + "/") for call in site.calls)


ROSTER = (
    "Sinh viên nộp hồ sơ.<table><tr><th>MSSV</th><th>Họ tên</th></tr>"
    "<tr><td>21520001</td><td>Nguyen Van A</td></tr></table>"
)


@pytest.mark.parametrize(
    "page",
    [
        article(title="Lịch họp giao ban"),
        article(body=ROSTER),
        article(body="Nhà trường nghỉ lễ."),
        article(body="Nộp hồ sơ học bổng. " * 1000),
        "<p>Trang mới</p>",
        404,
        410,
        httpx.Response(200, content=b"%PDF", headers={"Content-Type": "application/pdf"}),
    ],
    ids=["title", "roster", "no_action", "long", "layout", "missing", "gone", "pdf"],
)
def test_an_unusable_page_is_rejected_without_quoting_it(site, client, page):
    site.pages["/bai-viet/a"] = page
    response = submit(client)
    assert (response.status_code, response.json()["code"]) == (422, "page_rejected")
    assert "Nguyen Van A" not in response.text and "bai-viet" not in response.text


def test_robots_rules_apply_to_submitted_pages(site, client):
    site.pages["/robots.txt"] = httpx.Response(200, text="User-agent: *\nDisallow: /bai-viet/")
    response = submit(client)
    assert (response.status_code, response.json()["code"]) == (422, "page_rejected")
    assert site.reads() == 0


@pytest.mark.parametrize("page", [500, 403, httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
def test_a_failing_site_is_reported_as_unavailable(site, client, page):
    site.pages["/bai-viet/a"] = page
    response = submit(client)
    assert (response.status_code, response.json()["code"]) == (502, "page_unavailable")
    site.pages["/bai-viet/a"] = article()
    assert submit(client).status_code == 200


def test_a_site_that_asks_for_a_pause_gets_no_further_request(site, client):
    site.pages["/bai-viet/a"] = httpx.Response(429, headers={"Retry-After": "900"})
    submit(client)
    calls = len(site.calls)
    response = submit(client, ROOT + "/bai-viet/b")
    assert response.json()["code"] == "page_unavailable"
    assert 890 <= int(response.headers["Retry-After"]) <= 900
    assert len(site.calls) == calls


def test_a_pause_requested_from_the_poller_also_holds(site, feed, client):
    site.pages["/loai-bai-viet/thong-bao-0"] = httpx.Response(429)
    feed.poll(NAME)
    calls = len(site.calls)
    assert submit(client).json()["code"] == "page_unavailable"
    assert len(site.calls) == calls


def test_the_reads_of_one_source_are_limited_per_hour(site, client, monkeypatch):
    monkeypatch.setattr(web_feed, "PAGE_READS", 2)
    for slug in "bcd":
        site.pages[f"/bai-viet/{slug}"] = article()
    codes = [submit(client, f"{ROOT}/bai-viet/{slug}").status_code for slug in "bcd"]
    assert codes == [200, 200, 429]
    refused = submit(client, ROOT + "/bai-viet/d")
    assert refused.json()["code"] == "rate_limited"
    assert 3500 < int(refused.headers["Retry-After"]) <= 3600
    assert submit(client, ROOT + "/bai-viet/b").status_code == 200  # Still held.


def test_a_long_crawl_delay_answers_busy_instead_of_waiting(site, feed, monkeypatch):
    monkeypatch.setattr(web_feed, "PAGE_WAIT", 0.5)
    site.pages["/robots.txt"] = httpx.Response(200, text="User-agent: *\nCrawl-delay: 60")
    response = submit(TestClient(create_app(schools=feed)))
    assert (response.status_code, response.json()["code"]) == (503, "busy")
    assert site.reads() == 0


def test_submissions_and_the_poller_never_request_a_site_at_once(feed, site, fast, monkeypatch):
    active, most, guard = 0, 0, threading.Lock()
    respond = site.respond

    def counted(request):
        nonlocal active, most
        with guard:
            active += 1
            most = max(most, active)
        threading.Event().wait(0.02)
        try:
            return respond(request)
        finally:
            with guard:
                active -= 1

    slugs = ["b", "c", "d"]
    for slug in slugs:
        site.pages[f"/bai-viet/{slug}"] = article()
    http = httpx.Client(transport=httpx.MockTransport(counted))
    feed = WebFeed(http, {NAME: SOURCES[NAME]})
    client = TestClient(create_app(schools=feed))
    with ThreadPoolExecutor(4) as pool:
        poll = pool.submit(feed.poll, NAME)
        pages = [pool.submit(submit, client, f"{ROOT}/bai-viet/{slug}") for slug in slugs]
        assert [page.result().status_code for page in pages] == [200] * 3
        poll.result()
    assert most == 1 and feed.status(NAME).state == "ok"


def test_waiting_submissions_leave_worker_threads_free(site, feed, fast):
    entered, release = threading.Event(), threading.Event()

    def hang(request):
        entered.set()
        release.wait(10)
        return site.respond(request)

    http = httpx.Client(transport=httpx.MockTransport(hang))
    client = TestClient(create_app(schools=WebFeed(http, {NAME: SOURCES[NAME]})))
    sessions = [bearer(client) for _ in range(web_feed.PAGE_READERS + 1)]
    with ThreadPoolExecutor(len(sessions)) as pool:
        try:
            first = pool.submit(submit, client, URL, sessions[0])
            assert entered.wait(5)
            rest = [pool.submit(submit, client, URL, session) for session in sessions[1:]]
            done = next(as_completed(rest, timeout=5))
            assert done.result().json()["code"] == "busy"
            assert client.get("/health").status_code == 200
        finally:
            release.set()
        results = sorted(future.result().status_code for future in [first, *rest])
    assert results == [200] * web_feed.PAGE_READERS + [503]
    assert site.reads() == 1
