"""Check background polling with synthetic pages, mocked HTTP and a fake clock."""

import threading
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest
from smartnotice.app import web_feed
from smartnotice.app.web_feed import WebFeed
from smartnotice.collectors.sources import SOURCES

NAME = "uit-student"
SOURCE = SOURCES[NAME]
LISTING = SOURCE.listing_url
ROOT = "https://ctsv.uit.edu.vn"
INTERVAL = 1800


def article(body="Sinh viên đăng ký học phần trước 30/12/2026.", title="Thông báo học phần"):
    return (
        f'<h1 id="page-title">{title}</h1><article><div class="submitted">22/12/2026</div>'
        f'<div class="field-name-body"><p>{body}</p></div></article>'
    )


def listing(*slugs, following=None, title="Thông báo học phần"):
    links = "".join(f'<p><a href="/bai-viet/{slug}">{title} {slug}</a></p>' for slug in slugs)
    pager = f'<p class="pager-next"><a href="{following}">sau</a></p>' if following else ""
    return f'<div id="content">{links}</div>{pager}'


def short_id(value):
    """Keep page bodies out of test names."""
    return value if isinstance(value, str) and value.isidentifier() and len(value) < 40 else "page"


class Site:
    """Serve mutable pages and advance a fake clock instead of sleeping."""

    def __init__(self):
        self.now = 1000.0
        self.pages = {"/robots.txt": 404}
        self.calls = []
        self.times = []

    def respond(self, request):
        path = request.url.raw_path.decode()
        self.calls.append(path)
        self.times.append(self.now)
        page = self.pages.get(path, 404)
        if isinstance(page, Exception):
            raise page
        if isinstance(page, httpx.Response):
            return page
        if isinstance(page, int):
            return httpx.Response(page)
        return httpx.Response(200, html=page)

    def list(self, *slugs, **options):
        self.pages["/loai-bai-viet/thong-bao-0"] = listing(*slugs, **options)

    def put(self, slug, page):
        self.pages[f"/bai-viet/{slug}"] = page

    def fetched(self):
        """Return article slugs requested since the last call."""
        slugs = [c.rsplit("/", 1)[1] for c in self.calls if c.startswith("/bai-viet/")]
        self.calls.clear()
        return slugs

    def wait(self, seconds):
        self.now += seconds
        return False


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def feed(site, monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: site.now, sleep=site.wait)
    monkeypatch.setattr("smartnotice.collectors.web.time", clock)
    client = httpx.Client(transport=httpx.MockTransport(site.respond))
    feed = WebFeed(client, {NAME: SOURCE}, interval=INTERVAL)
    monkeypatch.setattr(feed._stop, "wait", site.wait)
    yield feed
    client.close()


def texts(feed):
    return {n.url.rsplit("/", 1)[1]: (n.revision, n.notice.text) for n in feed.notices(NAME)}


def test_first_poll_publishes_prepared_notices_in_listing_order(site, feed):
    site.list("b", "a")
    site.put("a", article())
    site.put("b", article("Sinh viên nộp hồ sơ. Liên hệ 0912345678.", "Học bổng của a@b.vn"))
    assert feed.status(NAME).state == "starting"
    assert feed.poll(NAME) == INTERVAL
    second, first = feed.notices(NAME)
    assert (first.url, first.revision, first.removed) == (ROOT + "/bai-viet/a", 1, False)
    assert (first.published, first.date_status) == (date(2026, 12, 22), "unverified")
    # An unverified page date must not resolve years or become a reference date.
    assert first.notice.reference_date is None
    assert first.notice.reference_date_origin == "missing"
    assert first.stream.startswith("feed-") and first.stream != second.stream
    assert "0912345678" not in second.notice.text and "a@b.vn" not in second.title
    status = feed.status(NAME)
    assert (status.state, status.code, status.notices, status.skipped) == ("ok", None, 2, {})
    assert status.last_success is not None


def test_unrelated_page_changes_keep_the_revision(site, feed):
    site.list("a")
    seen = []
    for body in ("Nộp A.", "Nộp A.", "Nộp B.", "Nộp A."):
        site.put("a", article(f"{body} Gọi 0912345678."))
        feed.poll(NAME)
        seen.append(texts(feed)["a"][0])
    assert seen == [1, 1, 2, 3]
    before = feed.notices(NAME)[0]
    # Scripts, posting dates and redacted values do not change the title or the text.
    noise = article("Nộp A. Gọi 0987654321.<script>1</script>")
    site.put("a", noise.replace("22/12/2026", "23/12/2026"))
    feed.poll(NAME)
    after = feed.notices(NAME)[0]
    assert after.revision == 3 and after.notice is before.notice
    assert (after.title, after.published) == (before.title, date(2026, 12, 23))
    assert after.checked_at >= before.checked_at and after.changed_at == before.changed_at


def test_a_title_change_raises_the_revision_and_keeps_the_prepared_text(site, feed):
    site.list("a")
    site.put("a", article(title="Thông báo học bổng, liên hệ a@b.vn"))
    feed.poll(NAME)
    before = feed.notices(NAME)[0]
    # Redaction hides the new address, and extra spaces are no change either.
    site.put("a", article(title="Thông báo  học bổng, liên hệ c@d.vn"))
    feed.poll(NAME)
    assert feed.notices(NAME)[0].revision == 1

    title = "[GIA HẠN đến 30/12/2026] Thông báo học bổng"
    site.put("a", article(title=title))
    feed.poll(NAME)
    after = feed.notices(NAME)[0]
    assert (after.title, after.revision) == (title, 2)
    assert after.changed_at == after.checked_at
    assert after.notice is before.notice


def test_new_links_are_read_before_known_ones_and_requests_stay_bounded(site, feed):
    old = [f"o{i}" for i in range(web_feed.MAX_ARTICLES)]
    for slug in old:
        site.put(slug, article(f"Nộp hồ sơ {slug}."))
    site.list(*old)
    feed.poll(NAME)
    assert site.fetched() == old
    new = ["n0", "n1"]
    for slug in new:
        site.put(slug, article(f"Nộp hồ sơ {slug}."))
    site.list(*new, *old)
    feed.poll(NAME)
    assert site.fetched() == new + old[: web_feed.MAX_ARTICLES - 2]
    feed.poll(NAME)
    # The ones that waited longest come next, including those pushed off the window.
    assert set(old[-2:]) <= set(site.fetched()[:2])
    assert len(feed.notices(NAME)) == web_feed.MAX_ARTICLES + 2


def test_rejected_pages_do_not_starve_followed_notices(site, feed):
    slugs = [f"r{i}" for i in range(web_feed.MAX_ARTICLES)]
    for slug in slugs:
        site.put(slug, article("Xem file."))
    site.put("good", article())
    site.list("good")
    feed.poll(NAME)
    site.list(*slugs, "good")
    for _ in range(2):
        feed.poll(NAME)
        fetched = site.fetched()
    assert "good" in fetched
    assert feed.status(NAME).state == "ok"
    assert feed.status(NAME).skipped == {"no_action_prose": web_feed.MAX_ARTICLES}


def test_rejected_pages_are_forgotten_once_unlisted(site, feed):
    site.list("a", "b")
    site.put("a", article("Xem file."))
    site.put("b", article())
    feed.poll(NAME)
    assert feed.status(NAME).skipped == {"no_action_prose": 1}
    site.list("b")
    feed.poll(NAME)
    assert feed.status(NAME).skipped == {}


def test_a_rejected_page_is_accepted_after_the_site_fixes_it(site, feed):
    site.list("a")
    site.put("a", article("Xem file."))
    feed.poll(NAME)
    assert feed.notices(NAME) == []
    site.put("a", article())
    feed.poll(NAME)
    assert texts(feed)["a"][0] == 1 and feed.status(NAME).skipped == {}


def test_notices_that_leave_the_listing_stay_until_newer_pages_replace_them(site, feed):
    site.put("first", article("Nộp hồ sơ đầu tiên."))
    site.list("first")
    feed.poll(NAME)
    for batch in range(3):
        slugs = [f"b{batch}x{i}" for i in range(web_feed.MAX_ARTICLES)]
        for slug in slugs:
            site.put(slug, article(f"Nộp hồ sơ {slug}."))
        site.list(*slugs)
        feed.poll(NAME)
        assert ("first" in texts(feed)) == (batch == 0)
    assert len(feed.notices(NAME)) == web_feed.MAX_PAGES


def test_short_listings_continue_to_older_pages_with_a_limit(site, feed):
    base = "/loai-bai-viet/thong-bao-0"
    site.list("p1", following=base + "?page=1")
    for page in range(1, 6):
        site.pages[f"{base}?page={page}"] = listing(
            f"p{page + 1}", following=f"{base}?page={page + 1}"
        )
    for page in range(1, 7):
        site.put(f"p{page}", article(f"Nộp hồ sơ {page}."))
    feed.poll(NAME)
    assert [c for c in site.calls if c.startswith(base)] == [
        base,
        base + "?page=1",
        base + "?page=2",
    ]
    assert list(texts(feed)) == ["p1", "p2", "p3"]


REPEATED = listing("a", following="/loai-bai-viet/thong-bao-0?page=2")


@pytest.mark.parametrize("end", [404, "<p>Không có bài viết</p>", REPEATED])
def test_the_end_of_the_listing_is_not_a_failure(site, feed, end):
    base = "/loai-bai-viet/thong-bao-0"
    site.list("a", following=base + "?page=1")
    site.pages[base + "?page=1"] = end
    site.put("a", article())
    feed.poll(NAME)
    assert feed.status(NAME).state == "ok" and list(texts(feed)) == ["a"]
    assert sum(call.startswith(base) for call in site.calls) == 2


PAGED = "User-agent: *\nDisallow: /loai-bai-viet/thong-bao-0?page="


@pytest.mark.parametrize(
    ("older", "robots"),
    [
        (500, 404),
        (403, 404),
        (httpx.ConnectTimeout("slow"), 404),
        (httpx.Response(302, headers={"location": "https://other.invalid/"}), 404),
        (httpx.Response(200, json={}), 404),
        (listing("old"), PAGED),
    ],
    ids=short_id,
)
def test_a_failing_older_listing_page_keeps_the_first_page(site, feed, older, robots):
    base = "/loai-bai-viet/thong-bao-0"
    site.list("a", following=base + "?page=1")
    site.pages |= {base + "?page=1": older, "/robots.txt": robots}
    site.put("a", article())
    assert feed.poll(NAME) == INTERVAL
    assert feed.status(NAME).state == "ok" and list(texts(feed)) == ["a"]


@pytest.mark.parametrize(
    ("status", "headers", "delay"), [(429, {}, INTERVAL), (503, {"retry-after": "4000"}, 4000)]
)
def test_an_older_listing_page_can_still_ask_the_feed_to_wait(site, feed, status, headers, delay):
    base = "/loai-bai-viet/thong-bao-0"
    site.list("a", following=base + "?page=1")
    site.pages[base + "?page=1"] = httpx.Response(status, headers=headers)
    site.put("a", article())
    assert feed.poll(NAME) == delay
    assert feed.status(NAME).code == f"http_{status}" and site.fetched() == []


def test_only_the_newest_listed_pages_are_followed(site, feed):
    slugs = [f"a{i}" for i in range(web_feed.MAX_ARTICLES + 5)]
    for slug in slugs:
        site.put(slug, article(f"Nộp hồ sơ {slug}."))
    site.list(*slugs)
    for _ in range(3):
        feed.poll(NAME)
    assert list(texts(feed)) == slugs[: web_feed.MAX_ARTICLES]


def test_a_repost_is_kept_once_until_the_original_disappears(site, feed):
    site.list("a")
    site.put("a", article())
    site.put("copy", article())
    feed.poll(NAME)
    site.list("copy", "a")
    feed.poll(NAME)
    assert list(texts(feed)) == ["a"]
    assert feed.status(NAME).skipped == {"duplicate": 1}
    site.put("a", 404)
    site.list("copy")
    for _ in range(3):
        feed.poll(NAME)
    assert {n.url[-4:]: n.removed for n in feed.notices(NAME)} == {"copy": False, "et/a": True}


def test_different_notices_may_share_their_body_text(site, feed):
    site.list("a", "b")
    site.put("a", article("Nộp hồ sơ tại phòng 101.", "Thông báo học bổng A"))
    site.put("b", article("Nộp hồ sơ tại phòng 101.", "Thông báo học bổng B"))
    feed.poll(NAME)
    assert [n.title[-1] for n in feed.notices(NAME)] == ["A", "B"]
    assert feed.status(NAME).skipped == {}


# 403 stands for any answer that says nothing about whether the article exists.
@pytest.mark.parametrize(
    "between", [500, 403, httpx.ReadTimeout("slow"), article("Xem file.")], ids=short_id
)
def test_misses_must_follow_each_other_to_mark_a_removal(site, feed, between):
    site.list("a", "b")
    site.put("a", article())
    site.put("b", article("Nộp hồ sơ khác."))
    feed.poll(NAME)
    for page in (404, between, 404):
        site.put("a", page)
        feed.poll(NAME)
    assert not any(n.removed for n in feed.notices(NAME))
    feed.poll(NAME)
    assert [n.removed for n in feed.notices(NAME)] == [True, False]


@pytest.mark.parametrize("status", [404, 410])
def test_removal_needs_two_consecutive_misses_and_can_be_undone(site, feed, status):
    site.list("a", "b")
    site.put("a", article())
    site.put("b", article("Nộp hồ sơ khác."))
    seen = []
    feed.poll(NAME)
    for page in (status, article(), status, status, article()):
        site.put("a", page)
        feed.poll(NAME)
        seen.append(next(n.removed for n in feed.notices(NAME) if n.url.endswith("/a")))
    assert seen == [False, False, False, True, False]
    assert texts(feed)["a"][0] == 1


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (article("Xem file."), "no_action_prose"),
        ("<html>Đăng nhập</html>", "body_selector_mismatch"),
        (article(title="Kết quả học bổng"), "excluded_title"),
        (article("Nộp hồ sơ. " + "x " * 9000), "too_long"),
        (article("Nộp hồ sơ. " + "a@b.vn " * 2200), "too_long"),
        (article("Nộp hồ sơ. " * 500_000), "invalid_response"),
        (
            httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}),
            "unsupported_content",
        ),
        (httpx.Response(302, headers={"location": "https://other.invalid/"}), "redirect_refused"),
        (httpx.Response(302, headers={"location": "http://ctsv.uit.edu.vn/x"}), "redirect_refused"),
        (403, "http_403"),
        (500, "http_500"),
        (httpx.ReadTimeout("slow"), "network_error"),
        (404, "http_404"),
    ],
    ids=short_id,
)
def test_one_bad_page_keeps_its_last_notice_and_the_other_pages(site, feed, page, reason):
    site.list("bad", "good", "fresh")
    site.put("good", article("Nộp hồ sơ tốt."))
    site.put("fresh", page)
    site.put("bad", article())
    feed.poll(NAME)
    kept = next(n for n in feed.notices(NAME) if n.url.endswith("/bad"))
    site.put("bad", page)
    site.put("good", article("Nộp hồ sơ tốt hơn."))
    assert feed.poll(NAME) == INTERVAL
    assert kept in feed.notices(NAME)
    assert texts(feed)["good"] == (2, "Nộp hồ sơ tốt hơn.")
    assert "fresh" not in texts(feed)
    assert feed.status(NAME).state == "ok" and feed.status(NAME).skipped == {reason: 2}


@pytest.mark.parametrize(
    ("page", "code", "delay"),
    [
        (500, "http_500", INTERVAL),
        (httpx.ConnectError("dns"), "network_error", INTERVAL),
        (403, "http_403", web_feed.MAX_DELAY),
        ("<html>Bảo trì</html>", "layout_changed", INTERVAL),
        (httpx.Response(200, json={}), "unsupported_content", INTERVAL),
        ("x" * 5_300_000, "invalid_response", INTERVAL),
        (
            httpx.Response(302, headers={"location": "https://other.invalid/"}),
            "redirect_refused",
            INTERVAL,
        ),
        (httpx.Response(429, headers={"retry-after": "7200"}), "http_429", 7200),
        (httpx.Response(503, headers={"retry-after": "5"}), "http_503", INTERVAL),
        (httpx.Response(503, headers={"retry-after": "9" * 30}), "http_503", web_feed.DAY),
        (httpx.Response(503, headers={"retry-after": "soon"}), "http_503", INTERVAL),
    ],
    ids=short_id,
)
def test_listing_failures_keep_notices_and_report_a_code(
    site, feed, page, code, delay, monkeypatch
):
    monkeypatch.setattr(web_feed, "monotonic", lambda: site.now)
    path = "/loai-bai-viet/thong-bao-0"
    site.pages[path] = page
    assert feed.poll(NAME) == delay
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("error", code)
    site.wait(delay)
    site.list("a")
    site.put("a", article())
    assert feed.poll(NAME) == INTERVAL
    success = feed.status(NAME).last_success
    site.pages[path] = page
    assert feed.poll(NAME) == delay
    status = feed.status(NAME)
    assert (status.state, status.code, status.notices) == ("stale", code, 1)
    assert status.last_success == success


def test_retry_after_accepts_an_http_date(site, feed):
    later = format_datetime(datetime.now(UTC) + timedelta(hours=3), usegmt=True)
    site.pages["/loai-bai-viet/thong-bao-0"] = httpx.Response(429, headers={"retry-after": later})
    assert feed.poll(NAME) == pytest.approx(3 * 3600, abs=30)


def test_repeated_failures_back_off_and_success_resets_the_delay(site, feed):
    site.pages["/loai-bai-viet/thong-bao-0"] = 500
    delays = [feed.poll(NAME) for _ in range(6)]
    assert delays == [1800, 3600, 7200, 14400, 21600, 21600]
    site.list("a")
    site.put("a", article())
    assert feed.poll(NAME) == INTERVAL
    site.pages["/loai-bai-viet/thong-bao-0"] = 500
    assert feed.poll(NAME) == INTERVAL


def test_an_outage_before_any_article_stops_the_cycle_early(site, feed):
    slugs = [f"a{i}" for i in range(8)]
    site.list(*slugs)
    for slug in slugs:
        site.put(slug, httpx.ConnectTimeout("down"))
    assert feed.poll(NAME) == INTERVAL
    assert site.fetched() == slugs[:3]
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("error", "network_error")


@pytest.mark.parametrize("page", [403, 500, httpx.ReadTimeout("slow")], ids=short_id)
def test_a_group_of_unreadable_articles_does_not_fail_a_working_source(site, feed, page):
    slugs = [f"a{i}" for i in range(8)]
    site.list(*slugs)
    for slug in slugs:
        site.put(slug, page if slug in slugs[2:5] else article(f"Nộp hồ sơ {slug}."))
    for _ in range(4):
        assert feed.poll(NAME) == INTERVAL
        assert feed.status(NAME).state == "ok"
        assert sorted(site.fetched()) == slugs
    assert len(texts(feed)) == 5


def test_unreadable_articles_at_the_top_delay_the_others_by_one_cycle(site, feed):
    slugs = [f"a{i}" for i in range(6)]
    site.list(*slugs)
    for slug in slugs:
        site.put(slug, 403 if slug in slugs[:3] else article(f"Nộp hồ sơ {slug}."))
    # Only a refused listing waits six hours. The other articles are still unread here.
    assert feed.poll(NAME) == INTERVAL
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("error", "http_403")
    for _ in range(3):
        assert feed.poll(NAME) == INTERVAL
        assert feed.status(NAME).state == "ok" and list(texts(feed)) == slugs[3:]


def test_missing_or_denied_articles_do_not_count_as_an_outage(site, feed):
    slugs = ["m0", "m1", "m2", "denied", "good"]
    site.list(*slugs)
    site.pages["/robots.txt"] = "User-agent: *\nDisallow: /bai-viet/denied"
    site.put("good", article())
    assert feed.poll(NAME) == INTERVAL
    assert feed.status(NAME).state == "ok" and list(texts(feed)) == ["good"]
    assert feed.status(NAME).skipped == {"http_404": 3, "robots_denied": 1}


@pytest.mark.parametrize(
    ("robots", "pages", "state", "code", "delay"),
    [
        ("User-agent: *\nDisallow: /bai-viet/", {}, "blocked", "robots_denied", web_feed.DAY),
        (404, {"a": 404, "b": 404}, "error", "http_404", INTERVAL),
        (404, {"a": 404, "b": 500}, "error", "http_404", INTERVAL),
        ("User-agent: *\nDisallow: /bai-viet/a", {"b": 500}, "error", "http_500", INTERVAL),
        (404, dict.fromkeys("ab", httpx.Response(200, json={})), "error", None, INTERVAL),
    ],
    ids=["denied", "missing", "mixed", "partly_denied", "files"],
)
def test_a_cycle_without_a_readable_article_fails(site, feed, robots, pages, state, code, delay):
    site.pages["/robots.txt"] = robots
    site.list("a", "b")
    for slug in "ab":
        site.put(slug, pages.get(slug, article()))
    assert feed.poll(NAME) == delay
    status = feed.status(NAME)
    assert (status.state, status.code) == (state, code or "unsupported_content")
    assert status.last_success is None


def test_an_outage_is_reported_even_with_few_articles(site, feed):
    site.list("a")
    site.put("a", 502)
    feed.poll(NAME)
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("error", "http_502")


@pytest.mark.parametrize(
    ("status", "headers", "delay"),
    [(429, {}, INTERVAL), (429, {"retry-after": "4000"}, 4000), (503, {"retry-after": "9"}, 1800)],
)
def test_rate_limiting_on_an_article_stops_the_cycle(site, feed, status, headers, delay):
    site.list("a", "b")
    site.put("a", httpx.Response(status, headers=headers))
    site.put("b", article())
    assert feed.poll(NAME) == delay
    assert site.fetched() == ["a"]


def test_scattered_failures_do_not_stop_the_cycle(site, feed):
    slugs = [f"a{i}" for i in range(7)]
    site.list(*slugs)
    for index, slug in enumerate(slugs):
        site.put(slug, article(f"Nộp hồ sơ {slug}.") if index % 2 else 500)
    feed.poll(NAME)
    assert site.fetched() == slugs
    assert feed.status(NAME).state == "ok" and feed.status(NAME).skipped == {"http_500": 4}


def test_a_missing_robots_file_during_a_cycle_is_not_a_removed_article(site, feed):
    slugs = ["a", "b", "c", "d"]
    site.list(*slugs)
    for slug in slugs:
        site.put(slug, article(f"Nộp hồ sơ {slug}."))
    started = site.now
    feed.poll(NAME)
    site.put("b", 404)
    feed.poll(NAME)
    # The rules expire after the first article of this cycle, just before b.
    site.now = started + web_feed.DAY - 1
    site.pages["/robots.txt"] = 410
    site.fetched()
    feed.poll(NAME)
    assert site.calls == ["/loai-bai-viet/thong-bao-0", "/bai-viet/a", "/robots.txt"]
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("stale", "http_410")
    assert not any(n.removed for n in feed.notices(NAME))


def test_listing_dates_reach_sources_whose_articles_show_none(site, monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: site.now, sleep=site.wait)
    monkeypatch.setattr("smartnotice.collectors.web.time", clock)
    name, seen = "ueh-training", []
    site.pages["/a"] = (
        '<div class="elementor-element-5906742"><h2>Thông báo học phần</h2></div>'
        '<div class="elementor-widget-theme-post-content"><p>Nộp hồ sơ.</p></div>'
    )
    with httpx.Client(transport=httpx.MockTransport(site.respond)) as client:
        feed = WebFeed(client, {name: SOURCES[name]})
        monkeypatch.setattr(feed._stop, "wait", site.wait)
        for day in ("20/12/2026", "21/12/2026"):
            site.pages["/category/tin-tuc/"] = (
                '<div class="jet-listing-grid__item"><h2><a href="/a">Thông báo học phần</a></h2>'
                f"<span>{day}</span></div>"
            )
            feed.poll(name)
            seen.append(feed.notices(name)[0].published)
    assert seen == [date(2026, 12, 20), date(2026, 12, 21)]


def test_articles_that_all_lose_their_layout_fail_the_source(site, feed):
    slugs = ["a", "b", "c"]
    site.list(*slugs)
    for slug in slugs:
        site.put(slug, article(f"Nộp hồ sơ {slug}."))
    feed.poll(NAME)
    for slug in slugs:
        site.put(slug, "<main>Giao diện mới</main>")
    feed.poll(NAME)
    status = feed.status(NAME)
    assert (status.state, status.code, status.notices) == ("stale", "layout_changed", 3)


@pytest.mark.parametrize(("changed", "state"), [(7, "stale"), (3, "stale"), (2, "ok")])
def test_unread_pages_do_not_hide_a_layout_change(site, feed, changed, state):
    slugs = [f"a{i}" for i in range(changed)]
    site.list("gone", *slugs)
    for slug in ("gone", *slugs):
        site.put(slug, article(f"Nộp hồ sơ {slug}."))
    feed.poll(NAME)
    site.put("gone", 404)
    for slug in slugs:
        site.put(slug, "<main>Giao diện mới</main>")
    feed.poll(NAME)
    status = feed.status(NAME)
    assert (status.state, status.code) == (state, "layout_changed" if state == "stale" else None)


def test_robots_denial_waits_for_the_next_robots_check(site, feed):
    site.pages["/robots.txt"] = "User-agent: *\nDisallow: /"
    site.list("a")
    site.put("a", article())
    assert feed.poll(NAME) == web_feed.DAY
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("blocked", "robots_denied")
    assert site.calls == ["/robots.txt"]
    site.now += web_feed.DAY
    site.pages["/robots.txt"] = "User-agent: *\nAllow: /"
    feed.poll(NAME)
    assert feed.status(NAME).state == "ok"


@pytest.mark.parametrize("robots", [500, 403, 410])
def test_unavailable_robots_stop_the_source(site, feed, robots):
    site.pages["/robots.txt"] = robots
    feed.poll(NAME)
    assert feed.status(NAME).code == f"http_{robots}" and site.calls == ["/robots.txt"]


def test_requests_keep_the_robots_spacing_between_polls_too(site, feed):
    site.pages["/robots.txt"] = "User-agent: *\nCrawl-delay: 10"
    site.list("a", "b")
    site.put("a", article())
    site.put("b", article("Nộp hồ sơ khác."))
    feed.poll(NAME)
    feed.poll(NAME)
    gaps = [b - a for a, b in zip(site.times[1:], site.times[2:], strict=False)]
    assert len(gaps) == 5 and min(gaps) >= 10


def test_unexpected_errors_are_contained_and_logged_without_text(site, feed, monkeypatch, caplog):
    site.list("a")
    site.put("a", article("Nộp hồ sơ bí mật."))

    def broken(*args, **kwargs):
        raise RuntimeError("hồ sơ bí mật")

    monkeypatch.setattr(web_feed, "parse_article", broken)
    assert feed.poll(NAME) == INTERVAL
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("error", "internal")
    assert "RuntimeError" in caplog.text and "test_web_feed.py" in caplog.text
    assert "bí mật" not in caplog.text


def test_configuration_errors_are_reported_before_any_request():
    with httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("request"))) as client:
        for interval in (0, 599, float("nan"), float("inf")):
            with pytest.raises(ValueError):
                WebFeed(client, interval=interval)
        feed = WebFeed(client)
        assert list(feed.sources) == list(SOURCES)
        with pytest.raises(KeyError):
            feed.status("unknown")


def slow_robots(request):
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nCrawl-delay: 60")
    return httpx.Response(200, html=listing("a"))


def test_threads_stop_promptly_while_waiting_between_requests():
    names = threading.active_count()
    with httpx.Client(transport=httpx.MockTransport(slow_robots)) as client:
        feed = WebFeed(client)
        feed.start()
        assert threading.active_count() == names + len(SOURCES)
        sleep(0.2)
        started = monotonic()
        assert feed.stop() is True
        assert monotonic() - started < 2
        assert threading.active_count() == names
    assert {feed.status(name).state for name in SOURCES} == {"starting"}


def test_one_failing_source_does_not_affect_another(monkeypatch):
    monkeypatch.setattr("smartnotice.collectors.web.WebCollector._pause", lambda *_: None)
    monkeypatch.setattr(web_feed._FeedCollector, "_pause", lambda *_: None)

    def respond(request):
        if request.url.host != "ctsv.uit.edu.vn":
            raise httpx.ConnectError("down")
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, html=article() if "/bai-viet/" in path else listing("a"))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        feed = WebFeed(client)
        feed.start()
        deadline = monotonic() + 10
        while monotonic() < deadline and "starting" in {feed.status(n).state for n in SOURCES}:
            sleep(0.02)
        feed.stop()
    states = {name: feed.status(name).state for name in SOURCES}
    assert states.pop(NAME) == "ok"
    assert set(states.values()) == {"error"}


@pytest.mark.parametrize("error", [RuntimeError("client closed"), httpx.ReadError("closed")])
def test_a_request_cut_off_by_the_shutdown_is_not_a_source_failure(error, caplog):
    entered, release = threading.Event(), threading.Event()

    def respond(request):
        entered.set()
        assert release.wait(10)
        raise error

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        feed = WebFeed(client, {NAME: SOURCE})
        feed.start()
        try:
            assert entered.wait(5)
            assert feed.stop(timeout=0.05) is False
        finally:
            release.set()
        assert feed.stop() is True
    assert (feed.status(NAME).state, feed.status(NAME).code) == ("starting", None)
    assert not caplog.records
