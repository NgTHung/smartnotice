"""Follow configured university listings in background threads and keep notices in memory."""

import hashlib
import logging
import math
import traceback
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from threading import Event, Lock, Thread
from time import monotonic
from typing import Literal

import httpx
from smartnotice.collectors.articles import NoticeRejected, parse_article
from smartnotice.collectors.sources import (
    SOURCES,
    ArticleLink,
    Source,
    discover_links,
    next_listing,
)
from smartnotice.collectors.web import (
    ROBOTS_SECONDS,
    CollectionPolicyError,
    RobotsDenied,
    UnsupportedContentError,
    WebCollector,
)
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import PrivacyRules
from smartnotice.schemas import Notice

from .contracts import WebInput
from .extraction import prepare_input

DAY = ROBOTS_SECONDS
MIN_INTERVAL = 600
MAX_DELAY = 6 * 3600
MAX_LISTINGS = 3
MAX_ARTICLES = 15
MAX_PAGES = 30
MAX_TEXT = 16000
MAX_CONSECUTIVE_FAILURES = 3
_LAYOUT = {"body_selector_mismatch", "title_selector_mismatch"}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeedNotice:
    """Hold the latest prepared text of one public article.

    revision starts at one and rises when the prepared text changes, also when it
    returns to an earlier version. published is an unverified candidate, so notice
    has no reference date. checked_at is the last time the site confirmed the text.
    removed means that the site reported the page missing twice in a row.
    """

    stream: str
    url: str
    title: str
    notice: Notice
    revision: int
    published: date | None
    date_status: str
    warnings: tuple[str, ...]
    changed_at: datetime
    checked_at: datetime
    removed: bool = False


@dataclass(frozen=True)
class FeedStatus:
    """Summarize one source for display.

    starting means that no poll has finished. stale keeps earlier notices after a
    failure, while error has none. blocked means that robots rules exclude the
    source. code names the failure, and skipped counts unusable pages by reason.
    """

    state: Literal["starting", "ok", "stale", "error", "blocked"]
    code: str | None
    last_success: datetime | None
    notices: int
    skipped: dict[str, int]


@dataclass
class _Page:
    link: ArticleLink
    tried: int = 0
    misses: int = 0
    reason: str | None = None
    notice: FeedNotice | None = None


class _Stopped(Exception):
    """Unwind a poll when the feed shuts down."""


class _LayoutChanged(ValueError):
    """Report a listing or a set of articles that no longer match the selectors."""


class _FeedCollector(WebCollector):
    def __init__(self, client: httpx.Client, stop: Event) -> None:
        super().__init__(client)
        self.stop = stop

    def _pause(self, seconds: float) -> None:
        if self.stop.wait(seconds):
            raise _Stopped


def _retry_after(exc: Exception) -> float:
    """Return the delay a site asked for, or zero without a usable request."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return 0
    value = exc.response.headers.get("retry-after", "").strip()
    if value.isdecimal():
        return min(int(value[:9]), DAY)
    try:
        delay = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
    except (ValueError, TypeError):  # TypeError: the date has no time zone.
        return 0
    return min(max(delay, 0), DAY)


def _classify(exc: Exception) -> str:
    """Name an expected failure, or return internal."""
    if isinstance(exc, NoticeRejected):
        return exc.reason
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    for kind, code in (
        (RobotsDenied, "robots_denied"),
        (CollectionPolicyError, "redirect_refused"),
        (UnsupportedContentError, "unsupported_content"),
        (_LayoutChanged, "layout_changed"),
        (httpx.HTTPError, "network_error"),
        (ValueError, "invalid_response"),
    ):
        if isinstance(exc, kind):
            return code
    return "internal"


@dataclass
class _SourceFeed:
    """Poll one source from a single thread. Readers take the lock."""

    name: str
    source: Source
    collector: WebCollector
    interval: float
    lock: Lock = field(default_factory=Lock)
    pages: dict[str, _Page] = field(default_factory=dict)
    state: str = "starting"
    code: str | None = None
    last_success: datetime | None = None
    failures: int = 0
    turn: int = 0

    def notices(self) -> list[FeedNotice]:
        with self.lock:
            return [page.notice for page in self.pages.values() if page.notice]

    def status(self) -> FeedStatus:
        with self.lock:
            held = sum(page.notice is not None for page in self.pages.values())
            state = "stale" if self.state == "error" and held else self.state
            skipped = Counter(page.reason for page in self.pages.values() if page.reason)
            return FeedStatus(state, self.code, self.last_success, held, dict(skipped))

    def poll(self) -> float:
        """Run one cycle and return the seconds to wait before the next."""
        try:
            self._follow(self._listed())
            self._read_articles()
        except _Stopped:
            raise
        except Exception as exc:  # A source must survive any failure of its site.
            return self._failed(exc)
        with self.lock:
            self.state, self.code, self.failures = "ok", None, 0
            self.last_success = datetime.now(UTC)
        return self.interval

    def _failed(self, exc: Exception) -> float:
        code = _classify(exc)
        if code == "internal":
            # The message can quote page text, so log the type and location only.
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            logger.error(
                "%s: %s at %s:%s", self.name, type(exc).__name__, frame.filename, frame.lineno
            )
        else:
            logger.warning("%s: %s", self.name, code)
        with self.lock:
            self.failures += 1
            self.state = "blocked" if isinstance(exc, RobotsDenied) else "error"
            self.code = code
        delay = min(self.interval * 2 ** min(self.failures - 1, 10), MAX_DELAY)
        if isinstance(exc, RobotsDenied):
            delay = DAY
        elif code == "http_403":
            delay = MAX_DELAY
        return max(delay, _retry_after(exc), self.interval)

    def _fetch(self, url: str) -> tuple[bytes, str]:
        return self.collector.fetch(url, allowed_origin=self.source.listing_url)

    def _listed(self) -> list[ArticleLink]:
        """Return the newest eligible links, reading older listing pages when few exist."""
        links: dict[str, ArticleLink] = {}
        url: str | None = self.source.listing_url
        for number in range(1, MAX_LISTINGS + 1):
            try:
                raw, final = self._fetch(url)
            except httpx.HTTPStatusError as exc:
                if number > 1 and exc.response.status_code == 404:
                    break
                raise
            try:
                found = discover_links(raw, final, self.source)
            except ValueError as exc:
                if number > 1:  # Some sites answer with an empty page after the last one.
                    break
                raise _LayoutChanged from exc
            new = {link.url: link for link in found if link.url not in links}
            links |= new
            eligible = [link for link in links.values() if link.reason == "eligible"]
            if not new or len(eligible) >= MAX_ARTICLES:
                break
            url = next_listing(raw, final, self.source, number)
            if url is None:
                break
        return eligible[:MAX_ARTICLES]

    def _follow(self, links: list[ArticleLink]) -> None:
        """Track listed pages first, then earlier notices while there is room."""
        with self.lock:
            pages = {}
            for link in links:
                pages[link.url] = self.pages.get(link.url) or _Page(link)
                pages[link.url].link = link
            for url, page in self.pages.items():
                if page.notice and len(pages) < MAX_PAGES:
                    pages.setdefault(url, page)
            self.pages = pages

    def _read_articles(self) -> None:
        # Untried pages sort first, then those that waited longest.
        pages = sorted(self.pages.values(), key=lambda page: page.tried)[:MAX_ARTICLES]
        failures, reasons = 0, []
        for page in pages:
            self.turn += 1
            page.tried = self.turn
            try:
                self._read(page)
                failures = 0
            except (httpx.HTTPError, ValueError) as exc:
                with self.lock:
                    page.reason = _classify(exc)
                if isinstance(exc, httpx.HTTPError) and not self._gone(page, exc):
                    failures += 1
                    limited = page.reason == "http_429" or _retry_after(exc)
                    if limited or failures in (MAX_CONSECUTIVE_FAILURES, len(pages)):
                        raise
                else:
                    failures = 0
            reasons.append(page.reason)
        if len(reasons) >= MAX_CONSECUTIVE_FAILURES and _LAYOUT.issuperset(reasons):
            raise _LayoutChanged

    def _gone(self, page: _Page, exc: httpx.HTTPError) -> bool:
        """Record a missing article. A missing robots file is a failure instead."""
        if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code not in (404, 410):
            return False
        if exc.request.url.path == "/robots.txt":
            return False
        page.misses += 1
        if page.notice and page.misses >= 2:
            with self.lock:
                page.notice = replace(page.notice, removed=True)
        return True

    def _read(self, page: _Page) -> None:
        raw, _ = self._fetch(page.link.url)
        page.misses = 0
        article = parse_article(raw, self.source, listed_date=page.link.listed_date)
        if len(article.text) > MAX_TEXT:
            raise NoticeRejected("too_long")
        stream = "feed-" + hashlib.sha256(page.link.url.encode()).hexdigest()[:20]
        notice = prepare_input(WebInput(kind="web", stream=stream, text=article.text))
        old, now = page.notice, datetime.now(UTC)
        if old is None:
            others = (other.notice for other in self.pages.values() if other.notice)
            if any(o.notice.text == notice.text and not o.removed for o in others):
                raise NoticeRejected("duplicate")
        changed = old is None or old.notice.text != notice.text
        title, _, _ = prepare_text(article.title, PrivacyRules())
        current = FeedNotice(
            stream=stream,
            url=page.link.url,
            title=title,
            notice=notice if changed else old.notice,
            revision=(old.revision if old else 0) + changed,
            published=article.date_candidate,
            date_status=article.date_status,
            warnings=article.warnings,
            changed_at=now if changed else old.changed_at,
            checked_at=now,
        )
        with self.lock:
            page.notice, page.reason = current, None


class WebFeed:
    """Share the latest public notices of several sources between all sessions.

    Each source has one thread, its own request spacing and its own failure delay.
    Notices live in memory only, and a restart reads them again. A failure or an
    unusable page never removes a notice that was read earlier. Publishing one
    article takes effect at once, so readers see results during a long first poll.
    """

    def __init__(
        self,
        client: httpx.Client,
        sources: Mapping[str, Source] = SOURCES,
        *,
        interval: float = 1800,
    ) -> None:
        """Borrow a client. Require a finite interval of at least MIN_INTERVAL seconds."""
        if not math.isfinite(interval) or interval < MIN_INTERVAL:
            raise ValueError(f"The poll interval must be at least {MIN_INTERVAL} seconds")
        self._stop = Event()
        self.sources = dict(sources)
        self._feeds = {
            name: _SourceFeed(name, source, _FeedCollector(client, self._stop), interval)
            for name, source in self.sources.items()
        }
        self._threads: list[Thread] = []

    def notices(self, name: str) -> list[FeedNotice]:
        """Return notices in listing order. Raise KeyError for an unknown source."""
        return self._feeds[name].notices()

    def status(self, name: str) -> FeedStatus:
        """Return the current state. Raise KeyError for an unknown source."""
        return self._feeds[name].status()

    def poll(self, name: str) -> float:
        """Read one source now and return the seconds to wait before the next poll.

        Site failures change the status instead of raising. Do not call this while
        the background threads run.
        """
        return self._feeds[name].poll()

    def start(self) -> None:
        """Start one daemon thread per source. Call once."""
        if self._threads or self._stop.is_set():
            raise RuntimeError("A feed can start only once")
        for name in self._feeds:
            self._threads.append(Thread(target=self._run, args=(name,), name=name, daemon=True))
            self._threads[-1].start()

    def stop(self, timeout: float = 5) -> None:
        """End waits at once and give a running request up to timeout seconds to finish."""
        self._stop.set()
        deadline = monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - monotonic()))

    def _run(self, name: str) -> None:
        try:
            while not self._stop.wait(self.poll(name)):
                pass
        except _Stopped:
            pass
