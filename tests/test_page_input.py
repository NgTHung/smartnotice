"""Check notices submitted by URL with synthetic pages and mocked HTTP."""

import string
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app import api, web_feed
from smartnotice.app.api import create_app
from smartnotice.app.contracts import Merge, Snapshot
from smartnotice.app.decisions import demo_decision
from smartnotice.app.errors import WorkerUnavailable
from smartnotice.app.extraction import extract_demo
from smartnotice.app.timeline import Timeline
from smartnotice.app.web_feed import WebFeed
from smartnotice.collectors.sources import SOURCES, page_url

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


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_WORKER_URL", "http://worker.invalid:8100")
    monkeypatch.setenv("SMARTNOTICE_WORKER_TOKEN", "fake-worker-token")
    notices = []

    def extract(notice):
        notices.append(notice)
        return extract_demo(notice).model_copy(update={"annotator_id": "bamibert-space"})

    monkeypatch.setattr(api, "extract_worker", extract)
    return SimpleNamespace(notices=notices)


def bearer(client):
    token = client.post("/v1/demo", json={"empty": True}).json()["token"]
    return {"Authorization": "Bearer " + token}


def submit(client, url=URL, headers=None):
    body = {"kind": "url", "url": url}
    return client.post("/v1/notices", json=body, headers=headers or bearer(client))


def test_a_page_of_a_followed_source_creates_a_task(client):
    response = submit(client)
    assert response.status_code == 200, response.text
    (task,) = response.json()["events"]
    assert task["notice_title"] == TITLE
    assert (task["action"], task["due"]) == ("Nộp hồ sơ học bổng", "2026-12-30")


def test_a_school_page_can_use_bamibert(client, worker):
    response = client.post(
        "/v1/notices",
        json={"kind": "url", "url": URL, "use_bamibert": True},
        headers=bearer(client),
    )
    assert response.status_code == 200 and len(worker.notices) == 1
    assert worker.notices[0].reference_date is None


def test_a_school_page_stays_local_without_the_flag(client, worker):
    headers = bearer(client)
    response = submit(client, headers=headers)
    (task,) = expand(client, response, headers)["events"]
    assert task["extractor"] == "demo-format"
    assert worker.notices == []


def test_an_unchanged_page_is_extracted_once(client, worker):
    headers = bearer(client)
    body = {"kind": "url", "url": URL, "use_bamibert": True}
    for _ in range(2):
        response = client.post("/v1/notices", json=body, headers=headers)
        assert response.status_code == 200, response.text
    assert len(worker.notices) == 1


def test_the_unverified_page_date_does_not_resolve_a_year(site, client):
    site.pages["/bai-viet/a"] = article(BODY.replace("/2026", ""))
    (task,) = submit(client).json()["events"]
    assert task["due"] is None


def page_urls(client, headers):
    """Return the saved page addresses of the only task."""
    (task,) = client.get("/v1/timeline", headers=headers).json()["events"]
    detail = client.get("/v1/events/" + task["id"], headers=headers).json()
    return detail["page_urls"], detail["task"]


def test_a_task_links_to_the_page_it_came_from(client):
    headers = bearer(client)
    submit(client, URL + "?utm_source=mail#top", headers)
    urls, task = page_urls(client, headers)
    assert urls == {task["notice_stream"]: URL}


def test_a_redirected_page_links_to_its_final_address(site, client):
    site.pages["/bai-viet/old"] = httpx.Response(301, headers={"location": URL})
    headers = bearer(client)
    submit(client, ROOT + "/bai-viet/old", headers)
    urls, _ = page_urls(client, headers)
    assert list(urls.values()) == [URL]


def test_pasted_text_has_no_page_link(client):
    headers = bearer(client)
    body = {"kind": "web", "stream": "course", "text": BODY}
    assert client.post("/v1/notices", json=body, headers=headers).status_code == 200
    assert page_urls(client, headers)[0] == {}


def forget_links(monkeypatch):
    """Save tasks as a version without page links did."""
    monkeypatch.setattr(Timeline, "link_page", lambda *_: [])


def test_adding_an_unchanged_page_again_links_an_older_task(client, monkeypatch):
    headers = bearer(client)
    with monkeypatch.context() as older:
        forget_links(older)
        submit(client, headers=headers)
    assert page_urls(client, headers)[0] == {}
    board = submit(client, headers=headers).json()
    urls, task = page_urls(client, headers)
    assert list(urls.values()) == [URL]
    assert task["version"] == 1 and board["changed"] == [task["id"]]
    assert submit(client, headers=headers).json()["changed"] == []


def test_a_listed_page_links_an_older_task(feed, client, monkeypatch):
    headers = bearer(client)
    forget_links(monkeypatch)
    submit(client, headers=headers)
    feed.poll(NAME)
    assert list(page_urls(client, headers)[0].values()) == [URL]


def test_page_links_follow_merges_restarts_and_removal(site, feed, fast):
    site.pages["/bai-viet/b"] = article(BODY.replace("30/12", "28/12"))
    tracker = Timeline(demo_decision)
    pages = [feed.read_page(ROOT + "/bai-viet/" + name, "client") for name in "ab"]
    for page in pages:
        tracker.commit(page.stream, page.notice, extract_demo(page.notice))
        tracker.link_page(page.stream, page.url)
    first, second = tracker.events.values()
    tracker.merge(second.id, Merge(version=1, into=first.id))
    state = tracker.snapshot().model_dump_json()
    tracker = Timeline.restore(Snapshot.model_validate_json(state), demo_decision)
    assert tracker.detail(first.id).page_urls == {page.stream: page.url for page in pages}

    tracker.remove(first.id, tracker.events[first.id].version)
    assert tracker.page_urls == {}
    assert tracker.link_page(pages[0].stream, pages[0].url) == []


def test_the_notice_stays_in_the_workspace_that_submitted_it(client):
    mine, other = bearer(client), bearer(client)
    assert len(submit(client, headers=mine).json()["events"]) == 1
    assert client.get("/v1/timeline", headers=other).json()["events"] == []


def test_title_only_update_keeps_the_action(site, client, monkeypatch):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    headers = bearer(client)
    with monkeypatch.context() as older:
        forget_links(older)
        first = submit(client, headers=headers).json()["events"][0]
    site.pages["/bai-viet/a"] = article(title="Học bổng mới")
    board = submit(client, headers=headers).json()
    (updated,) = board["events"]
    assert board["changed"] == [first["id"]]
    assert list(page_urls(client, headers)[0].values()) == [URL]
    assert updated["id"] == first["id"]
    assert updated["notice_title"] == "Học bổng mới"


def test_a_changed_page_revises_the_task(site, client, monkeypatch):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    headers = bearer(client)
    submit(client, headers=headers)
    assert submit(client, headers=headers).json()["last_change"] == 1
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    # The fragment and the default port name the same page.
    (task,) = submit(client, ROOT + ":443/bai-viet/a#top", headers).json()["events"]
    assert (task["due"], task["version"]) == ("2026-12-31", 2)


def test_a_redirected_address_names_the_same_notice(site, client):
    site.pages["/node/7"] = httpx.Response(301, headers={"Location": "/bai-viet/a"})
    headers = bearer(client)
    submit(client, headers=headers)
    board = submit(client, ROOT + "/node/7", headers).json()
    assert len(board["events"]) == board["last_change"] == 1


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
        ROOT + "/files/a%2Epdf",
        ROOT + "/robots.txt",
        ROOT + "/%72obots.txt?a=1",
        ROOT + "/a/../robots.txt",
        ROOT + "/a/%2e%2e/robots.txt",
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


def test_the_poller_respects_a_pause_requested_from_a_submission(site, feed, client):
    site.pages["/bai-viet/a"] = httpx.Response(429, headers={"Retry-After": "3600"})
    submit(client)
    calls = len(site.calls)
    assert 3590 <= feed.poll(NAME) <= 3600
    assert len(site.calls) == calls
    assert feed.status(NAME).state == "starting"


def test_a_pause_during_a_poll_ends_it_and_keeps_the_page_in_turn(site, feed, fast):
    fetch, source = feed._feeds[NAME]._fetch, feed._feeds[NAME]

    def paused(url):
        if url == URL:
            source.quiet_until = web_feed.monotonic() + 900
        return fetch(url)

    source._fetch = paused
    assert 890 <= feed.poll(NAME) <= 900
    assert site.reads() == 0 and source.pages[URL].tried == 0
    source._fetch, source.quiet_until = fetch, 0
    feed.poll(NAME)
    assert site.reads() == 1 and feed.status(NAME).state == "ok"


def test_a_shorter_pause_does_not_replace_a_longer_one(site, feed, fast):
    source = feed._feeds[NAME]
    source.quiet_until = longest = web_feed.monotonic() + 0.05
    site.pages["/bai-viet/a"] = httpx.Response(503, headers={"Retry-After": "60"})
    while source.quiet_until > web_feed.monotonic():
        pass
    with pytest.raises(httpx.HTTPStatusError):
        source._fetch(URL)
    assert source.quiet_until > longest

    def slow(url, allowed_origin):
        # A longer pause arrives while this request runs.
        source.quiet_until = web_feed.monotonic() + 3600
        return web_feed._FeedCollector.fetch(source.collector, url, allowed_origin=allowed_origin)

    source.quiet_until, source.collector.fetch = 0, slow
    with pytest.raises(httpx.HTTPStatusError):
        source._fetch(URL)
    assert source.quiet_until - web_feed.monotonic() > 3500


def test_a_waiting_submission_sends_no_request_after_a_pause(feed, site, fast):
    entered, release = threading.Event(), threading.Event()

    def refuse(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        site.calls.append(str(request.url))
        entered.set()
        release.wait(10)
        return httpx.Response(429, headers={"Retry-After": "900"})

    http = httpx.Client(transport=httpx.MockTransport(refuse))
    client = TestClient(create_app(schools=WebFeed(http, {NAME: SOURCES[NAME]})))
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(submit, client)
        assert entered.wait(5)
        second = pool.submit(submit, client, ROOT + "/bai-viet/b")
        release.set()
        codes = {first.result().json()["code"], second.result().json()["code"]}
    assert codes == {"page_unavailable"} and len(site.calls) == 1


def test_a_redirect_to_the_robots_rules_does_not_pause_the_site(site, client):
    location = {"Location": "/robots.txt"}
    site.pages["/go"] = httpx.Response(302, headers=location)
    assert submit(client, ROOT + "/go").json()["code"] == "page_rejected"
    assert submit(client).status_code == 200


def test_a_page_that_returns_to_an_earlier_version_revises_its_task(site, client, monkeypatch):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    headers, dues = bearer(client), []
    for day in ("30/12", "31/12", "30/12", "30/12"):
        site.pages["/bai-viet/a"] = article(BODY.replace("30/12", day))
        board = submit(client, headers=headers).json()
        dues.append((board["events"][0]["due"], board["last_change"]))
    assert dues == [("2026-12-30", 1), ("2026-12-31", 2), ("2026-12-30", 3), ("2026-12-30", 3)]


@pytest.mark.parametrize(
    ("first_remote", "last_remote"), [(False, False), (False, True), (True, False)]
)
def test_a_returning_page_revises_tasks_across_extractors(
    site, client, monkeypatch, worker, first_remote, last_remote
):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    headers = bearer(client)
    body = {"kind": "url", "url": URL, "use_bamibert": first_remote}

    original = client.post("/v1/notices", json=body, headers=headers)
    assert original.status_code == 200
    (task,) = original.json()["events"]
    site.pages["/bai-viet/a"] = article(
        BODY.replace("30/12", "31/12") + "<br>Đăng ký seminar | K24 | Hạn 30/12/2026 | Moodle"
    )
    revised = client.post("/v1/notices", json=body, headers=headers)
    assert revised.status_code == 200
    assert {item["due"] for item in revised.json()["events"]} == {"2026-12-30", "2026-12-31"}
    edited = client.patch(
        f"/v1/events/{task['id']}", json={"version": 2, "status": "done"}, headers=headers
    )
    assert edited.status_code == 200

    site.pages["/bai-viet/a"] = article()
    body["use_bamibert"] = last_remote
    returned = client.post("/v1/notices", json=body, headers=headers)
    assert returned.status_code == 200
    board = returned.json()
    assert board["changed"] == [task["id"]]
    current = next(item for item in board["events"] if item["id"] == task["id"])
    assert (current["due"], current["status"], current["version"]) == ("2026-12-30", "done", 4)
    assert {item["action"] for item in board["events"]} == {task["action"], "Đăng ký seminar"}
    detail = client.get(f"/v1/events/{task['id']}", headers=headers).json()
    assert detail["changes"][-1]["kind"] == "revised"

    repeated = client.post("/v1/notices", json=body, headers=headers)
    assert repeated.status_code == 200 and repeated.json() == board | {"changed": []}


def shorten_actions(extract, length):
    """Return the extractor with every ACTION span cut to its first characters."""

    def shortened(notice):
        annotation = extract(notice)
        spans = [
            s.model_copy(update={"end": s.start + length, "text": s.text[:length]})
            if s.label == "ACTION"
            else s
            for s in annotation.spans
        ]
        return annotation.model_copy(update={"spans": spans})

    return shortened


@pytest.mark.parametrize("first_remote", [False, True])
def test_a_returning_page_revises_its_task_despite_another_action_span(
    site, client, monkeypatch, worker, first_remote
):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    monkeypatch.setattr(
        api, "extract_worker", shorten_actions(api.extract_worker, len("Nộp hồ sơ"))
    )
    headers = bearer(client)

    def read(day, remote):
        site.pages["/bai-viet/a"] = article(BODY.replace("30/12", day))
        body = {"kind": "url", "url": URL, "use_bamibert": remote}
        response = client.post("/v1/notices", json=body, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    (task,) = read("30/12", first_remote)["events"]
    read("31/12", first_remote)
    done = {"version": 2, "status": "done"}
    client.patch(f"/v1/events/{task['id']}", json=done, headers=headers)

    board = read("30/12", not first_remote)
    (current,) = board["events"]
    assert (current["id"], current["due"], current["status"]) == (task["id"], "2026-12-30", "done")
    detail = client.get(f"/v1/events/{task['id']}", headers=headers).json()
    assert [c["kind"] for c in detail["changes"]] == ["created", "revised", "edited", "revised"]
    # Both wordings now name the task, so a later version cannot split it.
    (later,) = read("29/12", not first_remote)["events"]
    assert (later["id"], later["due"]) == (task["id"], "2026-12-29")


def test_a_returning_page_with_an_ambiguous_action_span_does_not_guess(
    site, client, monkeypatch, worker
):
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    headers = bearer(client)
    page = "Nộp hồ sơ A, nộp hồ sơ B | K24 | Hạn 30/12/2026"
    first, second = "Nộp hồ sơ A", "nộp hồ sơ B"

    def both(notice):
        annotation = extract_demo(notice)
        (action,) = [s for s in annotation.spans if s.label == "ACTION"]
        (event,) = annotation.events
        rows = [(f"x{i}", notice.text.index(text), text) for i, text in enumerate((first, second))]
        spans = [
            action.model_copy(update={"span_id": i, "start": at, "end": at + len(t), "text": t})
            for i, at, t in rows
        ]
        events = [event.model_copy(update={"event_id": i, "action_span_id": i}) for i, _, _ in rows]
        kept = [s for s in annotation.spans if s.label != "ACTION"]
        update = {"annotator_id": "bamibert-space", "spans": spans + kept, "events": events}
        return annotation.model_copy(update=update)

    monkeypatch.setattr(api, "extract_worker", both)
    for day, remote in (("30/12", True), ("31/12", True), ("30/12", False)):
        site.pages["/bai-viet/a"] = article(page.replace("30/12", day))
        body = {"kind": "url", "url": URL, "use_bamibert": remote}
        response = client.post("/v1/notices", json=body, headers=headers)
        assert response.status_code == 200, response.text
    dues = {t["action"]: t["due"] for t in response.json()["events"]}
    assert dues == {
        first: "2026-12-31",
        second: "2026-12-31",
        "Nộp hồ sơ A, nộp hồ sơ B": "2026-12-30",
    }


def test_an_extractor_switch_on_an_unchanged_page_keeps_its_task(client, worker):
    headers = bearer(client)
    original = submit(client, headers=headers)
    assert original.status_code == 200
    (task,) = original.json()["events"]
    response = client.post(
        "/v1/notices", json={"kind": "url", "url": URL, "use_bamibert": True}, headers=headers
    )
    board = expand(client, response, headers)
    (switched,) = board["events"]
    assert (switched["id"], switched["due"], switched["extractor"]) == (
        task["id"],
        task["due"],
        "bamibert-space",
    )
    assert board["changes"][-1]["kind"] == "reextracted"


def test_a_repeated_text_snapshot_stays_a_replay(client):
    headers = bearer(client)
    for day in ("30/12", "31/12", "30/12"):
        body = {"kind": "web", "stream": "course", "text": BODY.replace("30/12", day)}
        board = client.post("/v1/notices", json=body, headers=headers).json()
    assert board["events"][0]["due"] == "2026-12-31"


def test_a_page_read_later_by_the_poller_replaces_the_submitted_copy(site, feed, client):
    headers = bearer(client)
    submit(client, headers=headers)
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    feed.poll(NAME)
    (task,) = submit(client, headers=headers).json()["events"]
    assert task["due"] == "2026-12-31"
    # A failed later check makes both copies doubtful.
    site.pages["/bai-viet/a"] = 500
    feed.poll(NAME)
    assert submit(client, headers=headers).json()["code"] == "page_unavailable"


def test_a_listed_link_that_redirects_has_one_stream(site, feed, client):
    listing = f'<div id="content"><a href="/content/7">{TITLE}</a></div>'
    site.pages["/loai-bai-viet/thong-bao-0"] = listing
    site.pages["/content/7"] = httpx.Response(301, headers={"Location": "/bai-viet/a"})
    feed.poll(NAME)
    headers = bearer(client)
    for address in (ROOT + "/content/7", URL):
        assert submit(client, address, headers).status_code == 200
    assert site.reads() == 1  # Both addresses use the copy of the poller.
    feed._feeds[NAME].pages.clear()
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    (task,) = submit(client, ROOT + "/content/7", headers).json()["events"]
    assert (task["due"], task["version"]) == ("2026-12-31", 2)
    # The poller replaces the copies held under both addresses.
    site.pages["/bai-viet/a"] = article()
    feed.poll(NAME)
    (task,) = submit(client, URL, headers).json()["events"]
    assert task["due"] == "2026-12-30"


def test_a_held_copy_needs_no_turn_and_no_reader(feed, client):
    submit(client)
    turn, readers = feed._feeds[NAME].collector.turn, feed._feeds[NAME].readers
    entered, release = threading.Event(), threading.Event()

    def occupy():
        with turn:
            entered.set()
            release.wait(10)

    for _ in range(web_feed.PAGE_READERS):
        assert readers.acquire(blocking=False)
    with ThreadPoolExecutor(1) as pool:
        pool.submit(occupy)
        try:
            assert entered.wait(5)
            assert submit(client).status_code == 200
        finally:
            release.set()


def test_tracking_parameters_do_not_make_another_page(site, client):
    headers = bearer(client)
    submit(client, headers=headers)
    board = submit(client, URL + "?fbclid=X&utm_source=zalo", headers).json()
    assert len(board["events"]) == site.reads() == 1
    site.pages["/index?id=7"] = article()
    assert submit(client, ROOT + "/index?utm_medium=a&id=7").status_code == 200


def test_spellings_of_one_address_name_one_page(site, client):
    site.pages["/th%C3%B4ng-b%C3%A1o?q=%C3%A1"] = article()
    headers = bearer(client)
    for path in (
        "/thông-báo?q=á",
        "/th%C3%B4ng-b%C3%A1o?q=%C3%A1",
        "/%74h%c3%b4ng-b%c3%a1o?q=%c3%a1",
    ):
        board = submit(client, ROOT + path, headers).json()
    assert len(board["events"]) == board["last_change"] == 1


@pytest.mark.parametrize("path", ["/x/../bai-viet/a", "/./bai-viet/a", "/x/%2e%2E/bai-viet/a"])
def test_dot_segments_name_the_page_that_the_site_serves(site, client, path):
    headers = bearer(client)
    submit(client, headers=headers)
    assert len(submit(client, ROOT + path, headers).json()["events"]) == 1
    assert site.reads() == len(site.calls) - 1 == 1  # The other request read robots.txt.


@pytest.mark.parametrize("path", ["/x/../bai-viet/a", "/./bai-viet/a", "/x/%2e%2E/bai-viet/a"])
def test_dot_segments_do_not_bypass_the_robots_rules(site, client, path):
    site.pages["/robots.txt"] = httpx.Response(200, text="User-agent: *\nDisallow: /bai-viet/")
    site.pages["/go"] = httpx.Response(302, headers={"Location": path})
    for address in (path, "/go"):
        response = submit(client, ROOT + address)
        assert (response.status_code, response.json()["code"]) == (422, "page_rejected")
    assert site.calls == [ROOT + "/robots.txt", ROOT + "/go"]


def linked(href, body=BODY):
    return f'<link rel="canonical" href="{href}">' + article(body)


def test_a_canonical_link_joins_the_spellings_with_and_without_a_slash(site, client):
    site.pages["/bai-viet/a"] = site.pages["/bai-viet/a/"] = linked("/bai-viet/a")
    headers = bearer(client)
    submit(client, headers=headers)
    assert len(submit(client, URL + "/", headers).json()["events"]) == 1


@pytest.mark.parametrize(
    "href", ["/", "/bai-viet", "https://example.org/bai-viet/a", "http://[::1"]
)
def test_a_wrong_canonical_link_does_not_join_pages(site, client, href):
    site.pages["/bai-viet/a"] = linked(href)
    site.pages["/bai-viet/b"] = linked(href, BODY.replace("30/12", "31/12"))
    headers = bearer(client)
    submit(client, headers=headers)
    board = submit(client, ROOT + "/bai-viet/b", headers).json()
    assert {task["due"] for task in board["events"]} == {"2026-12-30", "2026-12-31"}


def redirected(site, *others):
    links = "".join(f'<a href="{path}">{TITLE}</a>' for path in ("/content/7", *others))
    site.pages["/loai-bai-viet/thong-bao-0"] = f'<div id="content">{links}</div>'
    site.pages["/content/7"] = httpx.Response(301, headers={"Location": "/bai-viet/a"})


def test_a_failed_check_of_a_redirecting_link_drops_the_submitted_copy(
    site, feed, client, monkeypatch
):
    redirected(site)
    feed.poll(NAME)
    headers = bearer(client)
    with monkeypatch.context() as patch:  # The copy of the poller is too old to answer.
        patch.setattr(feed._feeds[NAME], "held", lambda url: None)
        submit(client, headers=headers)
    site.pages["/content/7"] = 500
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    feed.poll(NAME)
    (task,) = submit(client, headers=headers).json()["events"]
    assert task["due"] == "2026-12-31"


def test_two_links_to_one_page_never_share_an_id(site, feed, fast):
    redirected(site, "/bai-viet/a")
    feed.poll(NAME)
    (before,) = feed.notices(NAME)
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    working, site.pages["/content/7"] = site.pages["/content/7"], 500
    feed.poll(NAME)
    # The link that still works takes over, so the listing shows the current text.
    (after,) = feed.notices(NAME)
    assert (after.stream, after.revision) == (before.stream, before.revision + 1)
    assert after.url == URL and "31/12" in after.notice.text
    site.pages["/content/7"] = working
    feed.poll(NAME)
    assert feed.notices(NAME)[0].url == URL and len(feed.notices(NAME)) == 1


def test_a_link_skipped_as_a_duplicate_uses_the_copy_of_the_other_link(site, feed, client):
    redirected(site, "/bai-viet/a")
    feed.poll(NAME)
    assert feed.status(NAME).skipped == {"duplicate": 1}
    calls = len(site.calls)
    assert submit(client).status_code == 200
    assert len(site.calls) == calls and not feed._feeds[NAME].reads


def test_a_failed_link_does_not_use_the_copy_of_the_other_link(site, feed, client):
    redirected(site, "/bai-viet/a")
    feed.poll(NAME)
    feed._feeds[NAME].pages[URL].reason = "http_500"
    calls = len(site.calls)
    assert submit(client).status_code == 200
    assert len(site.calls) == calls + 1


class Cut(httpx.SyncByteStream):
    def __iter__(self):
        yield b"<h1"
        raise httpx.ReadError("cut off")


def test_a_page_that_is_cut_off_is_unavailable_and_does_not_stop_the_poll(site, feed, client):
    slugs = ("a", "b", "c")
    links = "".join(f'<a href="/bai-viet/{slug}">{TITLE} {slug}</a>' for slug in slugs)
    site.pages["/loai-bai-viet/thong-bao-0"] = f'<div id="content">{links}</div>'
    for slug in slugs:
        site.pages[f"/bai-viet/{slug}"] = article(title=f"{TITLE} {slug}")
    html = {"Content-Type": "text/html"}
    site.pages["/bai-viet/b"] = httpx.Response(200, headers=html, stream=Cut())
    response = submit(client, ROOT + "/bai-viet/b")
    assert (response.status_code, response.json()["code"]) == (502, "page_unavailable")
    feed.poll(NAME)
    assert (feed.status(NAME).state, len(feed.notices(NAME))) == ("ok", 2)


def test_robots_rules_that_are_cut_off_pause_the_site(site, client):
    site.pages["/robots.txt"] = httpx.Response(200, stream=Cut())
    response = submit(client)
    assert response.json()["code"] == "page_unavailable"
    assert 50 < int(response.headers["Retry-After"]) <= 60


@pytest.mark.parametrize("now", [65158.994, 8175.163, 65200.749])
def test_a_wait_is_never_longer_than_its_limit(site, client, monkeypatch, now):
    monkeypatch.setattr(web_feed, "monotonic", lambda: now)
    monkeypatch.setattr(web_feed, "CLIENT_READS", 1)
    submit(client, ROOT + "/bai-viet/missing")
    assert submit(client).headers["Retry-After"] == "3600"
    monkeypatch.setattr(web_feed, "CLIENT_READS", 9)
    monkeypatch.setattr(web_feed, "PAGE_READS", 1)
    assert submit(client).headers["Retry-After"] == "3600"
    monkeypatch.setattr(web_feed, "PAGE_READS", 9)
    site.pages["/bai-viet/a"] = httpx.Response(429, headers={"Retry-After": "900"})
    assert [submit(client).headers["Retry-After"] for _ in range(2)] == ["900", "900"]


def test_an_internal_fault_is_logged_without_page_text(client, monkeypatch, caplog):
    def fail(*_, **__):
        raise ValueError("Nguyen Van A")

    monkeypatch.setattr(web_feed, "parse_article", fail)
    assert submit(client).json()["code"] == "page_rejected"
    (record,) = [r for r in caplog.records if r.name == web_feed.logger.name]
    assert "ValueError at" in record.getMessage() and "test_page_input.py" in record.getMessage()
    assert "Nguyen Van A" not in caplog.text and "bai-viet" not in caplog.text


def test_a_refused_page_is_not_logged_as_a_fault(site, client, caplog):
    site.pages["/bai-viet/a"] = article(body=ROSTER)
    submit(client)
    assert not [r for r in caplog.records if r.name == web_feed.logger.name]


def test_an_encoded_separator_stays_encoded():
    source = SOURCES[NAME]
    assert page_url(ROOT + "/a%2fb?c=%26%25", source) == ROOT + "/a%2Fb?c=%26%25"
    assert page_url(ROOT + "/a/b", source) != page_url(ROOT + "/a%2Fb", source)


@pytest.mark.parametrize("listed", [False, True])
def test_a_newer_copy_replaces_every_address_of_a_page(site, feed, client, listed):
    for path in ("/node/7", "/content/7"):
        site.pages[path] = httpx.Response(301, headers={"Location": "/bai-viet/a"})
    if listed:
        listing = f'<div id="content"><a href="/node/7">{TITLE}</a></div>'
        site.pages["/loai-bai-viet/thong-bao-0"] = listing
        feed.poll(NAME)
    headers = bearer(client)
    submit(client, ROOT + "/node/7", headers)
    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "31/12"))
    for path in ("/content/7", "/node/7"):
        (task,) = submit(client, ROOT + path, headers).json()["events"]
        assert (task["due"], task["version"]) == ("2026-12-31", 2)


def test_one_client_cannot_use_up_the_limit_of_a_source(site, feed, monkeypatch):
    monkeypatch.setattr(web_feed, "CLIENT_READS", 2)
    monkeypatch.setattr(web_feed._FeedCollector, "_pause", lambda *_: None)
    app = create_app(schools=feed)
    mine, other = (TestClient(app, client=(host, 5000)) for host in ("192.0.2.1", "192.0.2.2"))
    codes = [submit(mine, f"{ROOT}/missing/{n}").status_code for n in range(3)]
    assert codes == [422, 422, 429]  # A new session does not reset the count.
    refused = submit(mine)
    assert refused.json()["code"] == "rate_limited"
    assert 3500 < int(refused.headers["Retry-After"]) <= 3600
    assert submit(other).status_code == 200
    assert submit(mine).status_code == 200  # Held by now, so it needs no request.


def test_a_slow_site_does_not_block_another(fast):
    entered, release = threading.Event(), threading.Event()
    body = (
        f'<h1 class="page-title">{TITLE}</h1><article><div class="bs-desc">{BODY}</div></article>'
    )

    def respond(request):
        if request.url.host == "dsa.ueh.edu.vn":
            return httpx.Response(200 if "robots" not in request.url.path else 404, html=body)
        entered.set()
        release.wait(10)
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(respond))
    feed = WebFeed(http, {name: SOURCES[name] for name in (NAME, "ueh-student")})
    client = TestClient(create_app(schools=feed))
    with ThreadPoolExecutor(web_feed.PAGE_READERS) as pool:
        try:
            for n in range(web_feed.PAGE_READERS):
                pool.submit(submit, client, f"{ROOT}/{n}")
            assert entered.wait(5)
            until = web_feed.monotonic() + 5
            while feed._feeds[NAME].readers._value and web_feed.monotonic() < until:
                threading.Event().wait(0.01)
            response = submit(client, "https://dsa.ueh.edu.vn/hoc-bong/a")
        finally:
            release.set()
    assert response.status_code == 200, response.text


def test_a_workspace_stays_usable_while_a_page_is_read(site, fast):
    entered, release = threading.Event(), threading.Event()

    def hang(request):
        entered.set()
        release.wait(10)
        return site.respond(request)

    http = httpx.Client(transport=httpx.MockTransport(hang))
    client = TestClient(create_app(schools=WebFeed(http, {NAME: SOURCES[NAME]})))
    headers = bearer(client)
    text = {"kind": "web", "stream": "course", "text": "Đăng ký hội thảo | K24 | Hạn 26/12/2026"}
    with ThreadPoolExecutor(1) as pool:
        page = pool.submit(submit, client, URL, headers)
        try:
            assert entered.wait(5)
            added = client.post("/v1/notices", json=text, headers=headers)
            # A second page could finish first and be replaced by the older one.
            second = submit(client, ROOT + "/bai-viet/b", headers)
        finally:
            release.set()
        assert added.status_code == 200, added.text
        assert (second.status_code, second.json()["code"]) == (503, "busy")
        assert len(page.result().json()["events"]) == 2


def test_unreachable_robots_rules_pause_the_site_shortly(site, feed, client):
    site.pages["/robots.txt"] = httpx.ConnectTimeout("slow")
    responses = [submit(client, f"{ROOT}/bai-viet/{n}") for n in range(5)]
    assert {r.json()["code"] for r in responses} == {"page_unavailable"}
    assert len(site.calls) == 1
    assert 50 < int(responses[-1].headers["Retry-After"]) <= 60
    assert 50 < feed.poll(NAME) <= 60


def test_the_status_shows_a_pause(site, client):
    def paused():
        return client.get("/v1/sources").json()[0]["paused_until"]

    assert paused() is None
    site.pages["/bai-viet/a"] = httpx.Response(429, headers={"Retry-After": "86400"})
    submit(client)
    left = datetime.fromisoformat(paused()) - datetime.now(UTC)
    assert timedelta(hours=23) < left <= timedelta(hours=24, seconds=1)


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
    assert not feed._feeds[NAME].reads  # No page was requested, so the limit is untouched.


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


def test_an_article_that_redirects_to_a_listed_one_gives_up_its_old_text(site, feed, fast):
    links = "".join(f'<a href="/bai-viet/{slug}">{TITLE} {slug}</a>' for slug in "ab")
    site.pages["/loai-bai-viet/thong-bao-0"] = f'<div id="content">{links}</div>'
    site.pages["/bai-viet/b"] = article(BODY.replace("30/12", "31/12"))
    feed.poll(NAME)
    assert len(feed.notices(NAME)) == 2
    site.pages["/bai-viet/a"] = httpx.Response(301, headers={"Location": "/bai-viet/b"})
    feed.poll(NAME)
    (left,) = feed.notices(NAME)
    assert left.url == ROOT + "/bai-viet/b" and "31/12" in left.notice.text
    assert feed.status(NAME).skipped == {"duplicate": 1}


@pytest.mark.parametrize(
    "robots",
    [
        httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"x")),
        httpx.Response(200, stream=httpx.ByteStream(b"x" * (5 * 1024 * 1024 + 1))),
    ],
    ids=["damaged", "too_large"],
)
def test_unreadable_robots_rules_pause_the_site(site, client, robots):
    site.pages["/robots.txt"] = robots
    responses = [submit(client) for _ in range(5)]
    assert {response.json()["code"] for response in responses} == {"page_unavailable"}
    assert site.calls == [ROOT + "/robots.txt"]
    assert 50 < int(responses[-1].headers["Retry-After"]) <= 60


def test_a_client_over_its_limit_takes_no_place_from_others(site, feed, fast, monkeypatch):
    monkeypatch.setattr(web_feed, "CLIENT_READS", 1)
    app = create_app(schools=feed)
    mine, other = (TestClient(app, client=(host, 5000)) for host in ("192.0.2.1", "192.0.2.2"))
    submit(mine, ROOT + "/missing")
    source = feed._feeds[NAME]
    entered, release = threading.Event(), threading.Event()

    def occupy():
        with source.collector.turn:
            entered.set()
            release.wait(4)

    with ThreadPoolExecutor(2) as pool:
        holding = pool.submit(occupy)
        try:
            assert entered.wait(5)
            # The refusal comes at once, without a reader slot or the turn at the site.
            assert submit(mine).json()["code"] == "rate_limited" and holding.running()
            waiting = pool.submit(submit, other)
        finally:
            release.set()
        assert waiting.result().status_code == 200


@pytest.mark.parametrize("polled", [False, True])
@pytest.mark.parametrize("page", [article(body=ROSTER), 404, 500], ids=["roster", "missing", "500"])
def test_a_failed_read_makes_every_copy_of_the_page_doubtful(site, feed, client, page, polled):
    headers = bearer(client)
    if polled:
        feed.poll(NAME)
    submit(client, headers=headers)
    site.pages["/node/7"] = httpx.Response(301, headers={"Location": "/bai-viet/a"})
    site.pages["/bai-viet/a"] = page
    refused = submit(client, ROOT + "/node/7", headers).json()["code"]
    assert refused in {"page_rejected", "page_unavailable"}
    assert submit(client, headers=headers).json()["code"] == refused


def test_a_poll_can_replace_a_notice_while_a_submission_looks_it_up(site, feed, client):
    links = "".join(f'<a href="/bai-viet/{slug}">{TITLE} {slug}</a>' for slug in "ab")
    site.pages["/loai-bai-viet/thong-bao-0"] = f'<div id="content">{links}</div>'
    site.pages["/bai-viet/b"] = article(BODY.replace("30/12", "31/12"))
    feed.poll(NAME)
    site.pages["/bai-viet/a"] = httpx.Response(301, headers={"Location": "/bai-viet/b"})
    page = feed._feeds[NAME].pages[URL]
    poll = threading.Thread(target=feed.poll, args=[NAME])

    class Switch(web_feed._Page):
        """Let the poller run right after the lookup has checked the last reason."""

        @property
        def reason(self):
            checked = self.__dict__["reason"]
            if threading.current_thread() is not poll and not poll.ident:
                poll.start()
                poll.join(0.5)
            return checked

        @reason.setter
        def reason(self, value):
            self.__dict__["reason"] = value

    page.__class__ = Switch
    response = submit(client)
    poll.join(5)
    assert response.status_code == 200 and not poll.is_alive()
    assert page.notice is None


@pytest.mark.parametrize(
    ("status", "headers", "pause"),
    [(500, {}, 60), (503, {"Retry-After": "4000"}, 4000), (403, {}, 1800), (429, {}, 1800)],
)
def test_a_server_error_for_robots_rules_pauses_the_site_shortly(
    site, feed, client, status, headers, pause
):
    site.pages["/robots.txt"] = httpx.Response(status, headers=headers)
    for _ in range(2):
        response = submit(client)
        assert response.json()["code"] == "page_unavailable"
        assert pause - 10 < int(response.headers["Retry-After"]) <= pause
    assert site.calls == [ROOT + "/robots.txt"]


def test_the_poller_keeps_its_own_delay_after_a_server_error_for_robots_rules(site, feed, client):
    site.pages["/robots.txt"] = 500
    assert feed.poll(NAME) == 1800
    site.pages["/robots.txt"] = 404
    feed._feeds[NAME].quiet_until -= 60
    assert submit(client).status_code == 200


def test_a_failed_submission_does_not_change_the_status_of_the_last_poll(site, feed, client):
    feed.poll(NAME)
    site.pages["/node/7"] = httpx.Response(301, headers={"Location": "/bai-viet/a"})
    site.pages["/bai-viet/a"] = 500
    assert submit(client, ROOT + "/node/7").status_code == 502
    assert feed.status(NAME).skipped == {}
    site.pages["/bai-viet/a"] = article()
    assert submit(client).status_code == 200
    assert feed.status(NAME).skipped == {} and site.reads() == 3


@pytest.mark.parametrize("character", [c for c in string.punctuation if c not in "%/?#&.-_~"])
def test_a_character_and_its_request_encoding_give_one_address(character):
    source = SOURCES[NAME]
    typed = page_url(f"{ROOT}/bai-viet/a{character}b?c=d{character}e", source)
    sent = str(httpx.URL(typed))
    assert sent == typed == page_url(sent, source)
    if character not in "!$'()*+,;:=@":  # Encoding a reserved character changes its meaning.
        code = f"%{ord(character):02x}"
        assert page_url(f"{ROOT}/bai-viet/a{code}b?c=d{code}e", source) == typed


def test_a_worker_only_page_never_reaches_the_space(client, monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake-space-token")
    monkeypatch.setattr(api, "extract_bamibert", lambda _: pytest.fail("The Space was called"))
    body = {"kind": "url", "url": URL, "use_bamibert": True, "worker_only": True}
    headers = bearer(client)
    without_worker = client.post("/v1/notices", json=body, headers=headers)
    assert (without_worker.status_code, without_worker.json()["code"]) == (503, "model_unavailable")

    def offline(notice):
        raise WorkerUnavailable("The BamiBERT worker is unavailable. Retry later.")

    monkeypatch.setenv("SMARTNOTICE_WORKER_URL", "http://worker.invalid:8100")
    monkeypatch.setenv("SMARTNOTICE_WORKER_TOKEN", "fake-worker-token")
    monkeypatch.setattr(api, "extract_worker", offline)
    refused = client.post("/v1/notices", json=body, headers=headers)
    assert (refused.status_code, refused.json()["code"]) == (503, "model_unavailable")
    assert client.get("/v1/timeline", headers=headers).json()["events"] == []


def test_worker_only_requires_bamibert(client):
    body = {"kind": "url", "url": URL, "worker_only": True}
    response = client.post("/v1/notices", json=body, headers=bearer(client))
    assert response.status_code == 422 and response.json()["code"] == "invalid_input"
