"""Follow configured university listings in background threads and keep notices in memory."""

import hashlib
import logging
import math
import os
import traceback
from collections import Counter, OrderedDict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from threading import BoundedSemaphore, Event, Lock, RLock, Thread
from time import monotonic
from typing import NamedTuple

import httpx
from smartnotice.collectors.articles import Article, NoticeRejected, parse_article
from smartnotice.collectors.sources import (
    SOURCES,
    ArticleLink,
    Source,
    canonical_url,
    discover_links,
    next_listing,
    page_url,
)
from smartnotice.collectors.web import (
    ROBOTS_SECONDS,
    CollectionPolicyError,
    RobotsDenied,
    UnsupportedContentError,
    WebCollector,
    is_robots,
)
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import PrivacyRules
from smartnotice.schemas import Notice

from .contracts import FeedState, WebInput
from .errors import Busy, InvalidInput, PageRejected, PageUnavailable, RateLimited
from .extraction import MAX_TEXT, NoticeTooLong, prepare_input

DAY = ROBOTS_SECONDS
MIN_INTERVAL = 600
POLL_MINUTES = "30"
MAX_DELAY = 6 * 3600
MAX_LISTINGS = 3
MAX_ARTICLES = 15
MAX_PAGES = 30
# An outage or a changed layout needs this many pages as evidence.
MIN_EVIDENCE = 3
PAGE_WAIT = 25  # Seconds a submitted page may wait before its last request starts.
PAGE_FRESH = 600  # Seconds during which a page read earlier answers a submission.
PAGE_READS = 60  # Submitted pages requested from one source in an hour.
CLIENT_READS = 20  # The share of PAGE_READS that one client can use.
PAGE_READERS = 4  # Readers of one source. Each occupies a worker thread of the service.
ROBOTS_PAUSE = 60  # Seconds without a request after robots.txt could not be read.
_LAYOUT = {"body_selector_mismatch", "title_selector_mismatch"}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeedNotice:
    """Hold the latest prepared text of one public article.

    revision starts at one and rises when the title or the prepared text changes, also
    when it returns to an earlier version. A new posting date alone does not raise it.
    published is an unverified candidate, so notice has no reference date. checked_at
    is the last time the site confirmed the notice.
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
    paused_until is set while no request may be sent, whoever caused the pause.
    """

    state: FeedState
    code: str | None
    last_success: datetime | None
    notices: int
    skipped: dict[str, int]
    paused_until: datetime | None = None


@dataclass
class _Page:
    link: ArticleLink
    tried: int = 0
    misses: int = 0
    reason: str | None = None  # Why the poller's last check found no usable text.
    notice: FeedNotice | None = None
    doubted: bool = False  # A submission failed to read this page after that check.


class PageCopy(NamedTuple):
    """Hold the prepared notice of one page, its stream and the public address that names it."""

    stream: str
    url: str
    notice: Notice


class _Stopped(Exception):
    """Unwind a poll when the feed shuts down."""


class _LayoutChanged(ValueError):
    """Report a listing or a set of articles that no longer match the selectors."""


class _RobotsUnreadable(ValueError):
    """Report a robots.txt that arrived damaged or too large."""


class _FeedCollector(WebCollector):
    """Share one request schedule between the poller and submitted pages.

    turn admits one fetch at a time. A submission holds it and sets deadline, after
    which no further request may start. requested tells whether a page request started
    since the holder of the turn cleared it; reading the robots rules does not count.
    """

    def __init__(self, client: httpx.Client, stop: Event) -> None:
        super().__init__(client)
        self.stop = stop
        self.turn = RLock()
        self.deadline: float | None = None
        self.requested = False

    def _get(self, url: str, *, html_only: bool = False) -> httpx.Response:
        # A page can redirect here. Its failure would look like missing robots rules.
        if html_only and is_robots(url):
            raise CollectionPolicyError("The robots rules are not a page")
        try:
            response = super()._get(url, html_only=html_only)
        except (Busy, _Stopped):  # The wait before the request ended it.
            raise
        except Exception as exc:
            self.requested |= html_only
            if not html_only and isinstance(exc, ValueError):
                raise _RobotsUnreadable from exc
            raise
        self.requested |= html_only
        return response

    def fetch(self, url: str, *, allowed_origin: str | None = None) -> tuple[bytes, str]:
        with self.turn:
            return super().fetch(url, allowed_origin=allowed_origin)

    def _pause(self, seconds: float) -> None:
        if self.deadline is not None and monotonic() + seconds > self.deadline:
            raise Busy("The school site is slow. Retry shortly.")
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


def _whole_seconds(wait: float) -> int:
    """Round a wait up. Float error in clock arithmetic must not add a second."""
    return max(1, math.ceil(round(wait, 3)))


def _site_wide(exc: Exception) -> bool:
    """Report whether a failed page means that the whole cycle must stop."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    robots = exc.request.url.path == "/robots.txt"
    return robots or exc.response.status_code == 429 or _retry_after(exc) > 0


def _pause_after(exc: Exception, interval: float) -> float:
    """Return how long a failure stops all requests to the site, or zero.

    A server error for robots.txt is often short, so it must not stop submissions for a
    whole interval. The poller adds its own delay after a failed cycle.
    """
    if _site_wide(exc):
        brief = exc.response.status_code >= 500
        return _retry_after(exc) or (ROBOTS_PAUSE if brief else interval)
    unreachable = isinstance(exc, httpx.RequestError) and is_robots(str(exc.request.url))
    return ROBOTS_PAUSE if unreachable or isinstance(exc, _RobotsUnreadable) else 0


def _missing(exc: Exception) -> bool:
    """Report whether the site answered that an article does not exist."""
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code in (404, 410)
        and exc.request.url.path != "/robots.txt"
    )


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


def _stream(page: str) -> str:
    return "feed-" + hashlib.sha256(page.encode()).hexdigest()[:20]


def _prepare(
    raw: bytes, source: Source, url: str, listed_date: date | None = None
) -> tuple[Article, PageCopy]:
    """Return the article and its redacted copy, or raise NoticeRejected.

    url is the address after redirects. With the canonical link of the page, it names
    the stream, so that a page has one stream however it was reached.
    """
    page = canonical_url(raw, url, source)
    if page is None:  # A removed article can redirect to the listing.
        raise NoticeRejected("body_selector_mismatch")
    article = parse_article(raw, source, listed_date=listed_date)
    if len(article.text) > MAX_TEXT:
        raise NoticeRejected("too_long")
    stream = _stream(page)
    try:
        notice = prepare_input(WebInput(kind="web", stream=stream, text=article.text))
    except NoticeTooLong as exc:
        raise NoticeRejected("too_long") from exc
    title, _, _ = prepare_text(article.title, PrivacyRules())
    notice = notice.model_copy(update={"notice_title": title or None})
    return article, PageCopy(stream, page, notice)


def _location(exc: Exception) -> str:
    """Name the type and code location of a fault. Its message can quote page text."""
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{type(exc).__name__} at {frame.filename}:{frame.lineno}"


def _refusal(exc: Exception) -> str:
    """Explain an unusable submitted page without quoting it."""
    code = _classify(exc)
    if code == "robots_denied":
        return "The site does not allow automated reading of this page. Paste its text instead."
    if code == "personal_roster":
        return "This page lists students, so it cannot be imported."
    if code == "too_long":
        return "This page is too long. Paste the part that concerns you."
    if _missing(exc):
        return "The site has no page at this address."
    return "No student notice could be read from this page. Paste its text instead."


@dataclass
class _SourceFeed:
    """Poll one source from a single thread. Readers take the lock.

    Submitted pages use the same collector. Its turn orders the requests and guards
    quiet_until. The lock guards reads and recent, which holds submitted pages by
    address, oldest first.
    readers bounds the submissions that read a page or wait for their turn, so a slow
    site cannot block the others.
    """

    name: str
    source: Source
    collector: _FeedCollector
    interval: float
    lock: Lock = field(default_factory=Lock)
    pages: dict[str, _Page] = field(default_factory=dict)
    state: str = "starting"
    code: str | None = None
    last_success: datetime | None = None
    failures: int = 0
    turn: int = 0
    quiet_until: float = 0  # No request may start before this time.
    reads: deque[tuple[float, str]] = field(default_factory=deque)  # Time and client.
    readers: BoundedSemaphore = field(default_factory=lambda: BoundedSemaphore(PAGE_READERS))
    recent: OrderedDict[str, tuple[float, PageCopy]] = field(default_factory=OrderedDict)

    def read_page(self, url: str, client: str) -> PageCopy:
        """Return the copy of a normalized URL, or raise a tracker error."""
        held = self.held(url)
        if held:
            return held
        # A refusal must not occupy a reader, or one client could block the others.
        self._check_quiet()
        self._check_reads(client)
        if not self.readers.acquire(blocking=False):
            raise Busy("Other pages of this school are being read. Retry shortly.")
        try:
            return self._read_in_turn(url, client)
        finally:
            self.readers.release()

    def _read_in_turn(self, url: str, client: str) -> PageCopy:
        if not self.collector.turn.acquire(timeout=PAGE_WAIT):
            raise Busy("The school site is slow. Retry shortly.")
        try:
            held = self.held(url)  # Another reader may have finished this page.
            if held:
                return held
            self._check_quiet()
            self._check_reads(client, count=True)
            self.collector.requested = False
            self.collector.deadline = monotonic() + PAGE_WAIT
            try:
                return self._read(url)
            finally:
                self.collector.deadline = None
                if not self.collector.requested:
                    with self.lock:
                        self.reads.pop()
        finally:
            self.collector.turn.release()

    def held(self, url: str) -> PageCopy | None:
        """Return the newest copy of a page if it was read within PAGE_FRESH seconds."""
        with self.lock:
            page = self.pages.get(url)
            if page is None or (page.notice is None and page.reason in {None, "duplicate"}):
                page = self._redirected(_stream(url))
            # The poller drops the copies here that its own later check replaces, so a
            # copy under another address of the same page is newer than the poller's.
            found = self.recent.get(url)
            if found is None and page and page.notice:
                same = (
                    held for held in self.recent.values() if held[1].stream == page.notice.stream
                )
                found = next(same, None)
            if found and monotonic() - found[0] < PAGE_FRESH:
                return found[1]
            # A failed or rejected check means that this copy may be outdated.
            if page is None or page.notice is None or page.notice.removed:
                return None
            if page.reason or page.doubted:
                return None
            age = (datetime.now(UTC) - page.notice.checked_at).total_seconds()
            if age >= PAGE_FRESH:
                return None
            item = page.notice
            notice = item.notice.model_copy(update={"notice_title": item.title or None})
            return PageCopy(item.stream, item.url, notice)

    def _redirected(self, stream: str) -> _Page | None:
        """Find the listed page that holds the notice of this stream."""
        pages = self.pages.values()
        return next((p for p in pages if p.notice and p.notice.stream == stream), None)

    def _check_quiet(self) -> None:
        wait = self.quiet_until - monotonic()
        if wait > 0:
            raise PageUnavailable(_whole_seconds(wait))

    def _check_reads(self, client: str, *, count: bool = False) -> None:
        """Raise RateLimited above an hourly limit, or count one more read."""
        now = monotonic()
        with self.lock:
            while self.reads and self.reads[0][0] <= now - 3600:
                self.reads.popleft()
            own = [read_at for read_at, reader in self.reads if reader == client]
            if len(own) >= CLIENT_READS:
                detail = "Too many pages of this school were requested from this network."
                raise RateLimited(detail + " Retry later.", _whole_seconds(own[0] + 3600 - now))
            if len(self.reads) >= PAGE_READS:
                wait = _whole_seconds(self.reads[0][0] + 3600 - now)
                detail = "Too many pages of this school were requested."
                raise RateLimited(detail + " Retry later.", wait)
            if count:
                self.reads.append((now, client))

    def _read(self, url: str) -> PageCopy:
        final = url
        try:
            raw, final = self._fetch(url)
            _, copy = _prepare(raw, self.source, final)
        except _Stopped:
            raise Busy("The service is stopping. Retry shortly.") from None
        except (httpx.HTTPError, ValueError) as exc:
            if _pause_after(exc, self.interval):
                raise PageUnavailable(_whole_seconds(self.quiet_until - monotonic())) from exc
            if isinstance(exc, httpx.HTTPError):  # Names the page that failed after redirects.
                final = str(exc.request.url)
            self._doubt(url, final)
            if isinstance(exc, httpx.HTTPError) and not _missing(exc):
                raise PageUnavailable from exc
            if _classify(exc) == "invalid_response":  # A damaged response or a fault here.
                logger.warning("%s: %s in a submitted page", self.name, _location(exc))
            raise PageRejected(_refusal(exc)) from exc
        self._replace_recent(url, copy.stream)
        now = monotonic()
        with self.lock:
            for address in {url, page_url(final, self.source)}:
                self.recent[address] = now, copy
                self.recent.move_to_end(address)
            # PAGE_READS bounds the copies that are still fresh.
            while self.recent and next(iter(self.recent.values()))[0] <= now - PAGE_FRESH:
                self.recent.popitem(last=False)
        return copy

    def _replace_recent(self, url: str, *streams: str) -> None:
        """Drop the submitted copies of a page that was just checked, under all addresses."""
        with self.lock:
            if url in self.recent:
                streams = {*streams, self.recent[url][1].stream}
            for address in [a for a, held in self.recent.items() if held[1].stream in streams]:
                del self.recent[address]

    def _doubt(self, url: str, final: str) -> None:
        """Stop using earlier copies of a page that failed under any of its addresses.

        The listing keeps its notice, and the status keeps describing the last poll.
        """
        addresses = {address for a in (url, final) if (address := page_url(a, self.source))}
        with self.lock:
            streams = {_stream(address) for address in addresses}
            streams |= {self.recent[a][1].stream for a in addresses if a in self.recent}
            for page in self.pages.values():
                listed = page.link.url in addresses
                if page.notice and (listed or page.notice.stream in streams):
                    page.doubted = True
                    streams.add(page.notice.stream)
        self._replace_recent(url, *streams)

    def notices(self) -> list[FeedNotice]:
        with self.lock:
            return [page.notice for page in self.pages.values() if page.notice]

    def status(self) -> FeedStatus:
        with self.lock:
            held = sum(page.notice is not None for page in self.pages.values())
            state = "stale" if self.state == "error" and held else self.state
            skipped = Counter(page.reason for page in self.pages.values() if page.reason)
            left = self.quiet_until - monotonic()
            paused = datetime.now(UTC) + timedelta(seconds=left) if left > 0 else None
            return FeedStatus(state, self.code, self.last_success, held, dict(skipped), paused)

    def poll(self) -> float:
        """Run one cycle and return the seconds to wait before the next.

        A pause ends the cycle without a failure, and the next one starts after it.
        """
        listed = False
        try:
            links = self._listed()
            listed = True
            self._follow(links)
            self._read_articles()
        except _Stopped:
            raise
        except PageUnavailable as exc:  # Only _check_quiet raises it here.
            logger.info("%s: paused", self.name)
            return exc.retry_after
        except Exception as exc:  # A source must survive any failure of its site.
            return self._failed(exc, listed)
        with self.lock:
            self.state, self.code, self.failures = "ok", None, 0
            self.last_success = datetime.now(UTC)
        return self.interval

    def _failed(self, exc: Exception, listed: bool) -> float:
        code = _classify(exc)
        if code == "internal":
            logger.error("%s: %s", self.name, _location(exc))
        else:
            logger.warning("%s: %s", self.name, code)
        with self.lock:
            self.failures += 1
            self.state = "blocked" if isinstance(exc, RobotsDenied) else "error"
            self.code = code
        delay = min(self.interval * 2 ** min(self.failures - 1, 10), MAX_DELAY)
        if isinstance(exc, RobotsDenied):
            delay = DAY
        elif code == "http_403" and not listed:
            delay = MAX_DELAY
        return max(delay, _retry_after(exc), self.interval)

    def _fetch(self, url: str) -> tuple[bytes, str]:
        """Fetch one page, or raise PageUnavailable during a pause.

        A pause is recorded before the turn ends, so no waiting reader can send one
        more request. A shorter pause never replaces a longer one.
        """
        with self.collector.turn:
            self._check_quiet()
            try:
                return self.collector.fetch(url, allowed_origin=self.source.listing_url)
            except Exception as exc:
                # The owner may close the client while a request runs. That is no site failure.
                if self.collector.stop.is_set():
                    raise _Stopped from None
                if pause := _pause_after(exc, self.interval):
                    self.quiet_until = max(self.quiet_until, monotonic() + pause)
                raise

    def _listed(self) -> list[ArticleLink]:
        """Return the newest eligible links, reading older listing pages when few exist.

        A failing older page ends the search, unless the site asks the feed to wait.
        """
        links: dict[str, ArticleLink] = {}
        url: str | None = self.source.listing_url
        for number in range(1, MAX_LISTINGS + 1):
            try:
                raw, final = self._fetch(url)
            except (httpx.HTTPError, ValueError) as exc:
                if number == 1 or _site_wide(exc):
                    raise
                logger.warning("%s: %s on an older listing page", self.name, _classify(exc))
                break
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
        """Read the due pages and raise when they show an outage or a changed layout.

        Requests and layouts count separately. A few failing pages cannot tell
        whether the site has a problem while other pages answer.
        """
        # Untried pages sort first, then those that waited longest.
        pages = sorted(self.pages.values(), key=lambda page: page.tried)[:MAX_ARTICLES]
        reasons: list[str | None] = []  # One entry per fetched page; None means accepted.
        errors: list[Exception] = []
        outages = 0
        for page in pages:
            tried = page.tried
            known = [page.notice.stream] if page.notice else []
            self.turn += 1
            page.tried = self.turn
            try:
                raw, final = self._fetch(page.link.url)
            except PageUnavailable:
                page.tried = tried  # Nothing was requested, so the page keeps its place.
                raise
            except (httpx.HTTPError, ValueError) as exc:
                self._replace_recent(page.link.url, *known)
                missing = self._missed(page, exc)
                errors.append(exc)
                outages += isinstance(exc, httpx.HTTPError) and not missing
                if _site_wide(exc) or (not reasons and outages == MIN_EVIDENCE):
                    raise
                continue
            page.misses = 0
            address = canonical_url(raw, final, self.source)
            self._replace_recent(page.link.url, *known, *([_stream(address)] if address else []))
            try:
                self._publish(page, raw, final)
            except ValueError as exc:
                with self.lock:
                    page.reason = _classify(exc)
            reasons.append(page.reason)
        if errors and not reasons:
            # A denial for some pages must not hide another failure for a whole day.
            raise next((e for e in errors if not isinstance(e, RobotsDenied)), errors[0])
        if len(reasons) >= MIN_EVIDENCE and _LAYOUT.issuperset(reasons):
            raise _LayoutChanged

    def _missed(self, page: _Page, exc: Exception) -> bool:
        """Record a failed request and return whether the site reports the article missing."""
        missing = _missing(exc)
        page.misses = page.misses + 1 if missing else 0
        with self.lock:
            page.reason = _classify(exc)
            if page.notice and page.misses >= 2:
                page.notice = replace(page.notice, removed=True)
        return missing

    def _publish(self, page: _Page, raw: bytes, final: str) -> None:
        """Store the notice of a fetched page, or raise ValueError for an unusable one."""
        link = page.link
        article, (stream, _, notice) = _prepare(raw, self.source, final, link.listed_date)
        title = notice.notice_title or ""
        old, now = page.notice, datetime.now(UTC)
        twin = self._redirected(stream)
        if twin not in (None, page):
            if twin.reason is None and not twin.doubted:
                with self.lock:
                    page.notice = None  # Its former address leads to the other page now.
                raise NoticeRejected("duplicate")
            old = twin.notice  # That link fails now, so this one continues its notice.
        elif old is None:
            # Different notices can share a short body, so a repost needs the same title too.
            others = (other.notice for other in self.pages.values() if other.notice)
            repost = (title, notice.text)
            if any((o.title, o.notice.text) == repost and not o.removed for o in others):
                raise NoticeRejected("duplicate")
        if old and old.notice.text == notice.text:
            notice = old.notice
        changed = old is None or (old.title, old.notice) != (title, notice)
        current = FeedNotice(
            stream=stream,
            url=page.link.url,
            title=title,
            notice=notice,
            revision=(old.revision if old else 0) + changed,
            published=article.date_candidate,
            date_status=article.date_status,
            warnings=article.warnings,
            changed_at=now if changed else old.changed_at,
            checked_at=now,
        )
        with self.lock:
            if twin:
                twin.notice = None
            page.notice, page.reason, page.doubted = current, None, False


class WebFeed:
    """Share the latest public notices of several sources between all visitors.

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

    @classmethod
    def from_env(cls) -> "WebFeed | None":
        """Follow the comma-separated `SMARTNOTICE_SOURCES`, or return None when it is empty.

        `SMARTNOTICE_POLL_MINUTES` sets the interval, by default 30 minutes. Raise
        ValueError with the variable name for an unknown source or an interval outside
        10 to 1440 minutes. The HTTP client stays open until the process ends.
        """
        listed = os.environ.get("SMARTNOTICE_SOURCES", "").split(",")
        names = [name for item in listed if (name := item.strip())]
        if not names:
            return None
        if not SOURCES.keys() >= set(names):
            raise ValueError(f"SMARTNOTICE_SOURCES accepts only {', '.join(SOURCES)}")
        minutes = os.environ.get("SMARTNOTICE_POLL_MINUTES", "").strip() or POLL_MINUTES
        # Limit the length first, because int() rejects very long numbers itself.
        if not (minutes.isdecimal() and len(minutes) < 5 and 10 <= int(minutes) <= 1440):
            raise ValueError("SMARTNOTICE_POLL_MINUTES must be a whole number from 10 to 1440")
        sources = {name: SOURCES[name] for name in names}
        return cls(httpx.Client(timeout=20), sources, interval=int(minutes) * 60)

    def notices(self, name: str) -> list[FeedNotice]:
        """Return notices in listing order. Raise KeyError for an unknown source."""
        return self._feeds[name].notices()

    def status(self, name: str) -> FeedStatus:
        """Return the current state. Raise KeyError for an unknown source."""
        return self._feeds[name].status()

    def listed_page(self, stream: str) -> str | None:
        """Return the address of a listed notice, or None for an unknown or removed one."""
        return next(
            (
                notice.url
                for feed in self._feeds.values()
                for notice in feed.notices()
                if notice.stream == stream and not notice.removed
            ),
            None,
        )

    def read_page(self, url: str, client: str) -> PageCopy:
        """Read one page of a followed source now and return its redacted copy.

        client names who asks, for the hourly limit of CLIENT_READS pages per source.

        The page follows the robots rules, request spacing and selectors of its source.
        A copy read within PAGE_FRESH seconds is returned without a request. The notice
        has no reference date, because nobody verified the date on the page.

        Raise InvalidInput for any other address, before a request. Raise PageRejected
        for an unusable page, PageUnavailable for a failing site, RateLimited above
        CLIENT_READS or PAGE_READS an hour, and Busy when the wait or PAGE_READERS is
        exceeded.
        """
        for feed in self._feeds.values():
            page = page_url(url, feed.source)
            if page:
                return feed.read_page(page, client)
        raise InvalidInput("This address is not a notice page of a followed school site")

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

    def stop(self, timeout: float = 5) -> bool:
        """End waits at once and give a running request up to timeout seconds to finish.

        Return whether every thread ended. A remaining thread ends with its request,
        and closing the client in the meantime is not recorded as a site failure.
        """
        self._stop.set()
        deadline = monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

    def _run(self, name: str) -> None:
        try:
            while not self._stop.wait(self.poll(name)):
                pass
        except _Stopped:
            pass
