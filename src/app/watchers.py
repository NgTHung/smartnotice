"""Poll operator-selected sources from a client and submit their notices."""

import base64
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from smartnotice.collectors.web import WebCollector
from smartnotice.parsers.email import parse_email_details
from smartnotice.parsers.html import parse_html

from .contracts import MailInput, SchoolNotice, UrlInput, WebInput

MAX_MAIL_BYTES = 525000
CONTENT_REJECTIONS = {
    "invalid_input",
    "no_events",
    "too_large",
    "conflict",
    "model_invalid_output",
    "extraction_timeout",
}
# A later pass can succeed for these, and other notices can succeed in this one.
POSTPONED = {"page_unavailable", "rate_limited"}


class MailTooLarge(ValueError):
    """Report a message above MAX_MAIL_BYTES."""


class WebWatcher(WebCollector):
    """Read an operator-selected page through the collector, rejecting off-origin redirects."""

    def __init__(self, client: httpx.Client, url: str, selector: str):
        super().__init__(client)
        self.origin(url)  # Reject an invalid URL before the first poll.
        self.url = url
        self.selector = selector

    def snapshot(self) -> WebInput:
        """Fetch selected text without inferring publication time from polling time."""
        raw, _ = self.fetch(self.url, allowed_origin=self.url)
        stream = sha256((self.url + "|" + self.selector).encode()).hexdigest()[:20]
        return WebInput(kind="web", stream=stream, text=parse_html(raw, self.selector))


def _mail_input(path: Path, directory: Path, consent_ref: str) -> MailInput:
    if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Only regular local mail files are supported")
    with path.open("rb") as file:
        raw = file.read(MAX_MAIL_BYTES + 1)
    if len(raw) > MAX_MAIL_BYTES:
        raise MailTooLarge("Mail exceeds the demo size limit")
    root = parse_email_details(raw).thread_key
    stream = sha256(root.encode() if root else raw).hexdigest()[:20]
    return MailInput(
        kind="email", stream=stream, eml=base64.b64encode(raw).decode(), consent_ref=consent_ref
    )


def mail_snapshots(
    directory: Path, consent_ref: str, *, skipped: Counter[str] | None = None
) -> Iterator[MailInput]:
    """Yield consent-covered local .eml files in modification order.

    Hash the thread root for revision matching. Without a root, isolate each
    message by content. An oversized or unreadable message, or a link, raises an
    error. With skipped, count it there by reason and continue with the next file.
    """
    if not consent_ref.strip() or not directory.is_dir():
        raise ValueError("Select a consent-covered mail directory")
    paths = sorted(directory.glob("*.eml"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    for path in paths:
        try:
            item = _mail_input(path, directory, consent_ref)
        except (ValueError, LookupError, OSError) as exc:
            if skipped is None:
                raise
            skipped["too_large" if isinstance(exc, MailTooLarge) else "unreadable"] += 1
            continue
        yield item


def _error_code(response: httpx.Response) -> str | None:
    try:
        return response.json().get("code")
    except (ValueError, AttributeError):
        return None


def forward_mail(
    items: Iterable[MailInput], send: Callable[[MailInput], None], rejected: set[str]
) -> Counter[str]:
    """Send each message in order and count the outcomes by code.

    A message whose content the service rejects is counted and does not block the
    next one. Its hash goes into rejected, and later passes with the same set skip
    it. Failures of the session or the service raise HTTPStatusError.
    """
    outcomes: Counter[str] = Counter()
    for item in items:
        digest = sha256(item.eml.encode()).hexdigest()
        if digest in rejected:
            continue
        try:
            send(item)
        except httpx.HTTPStatusError as exc:
            code = _error_code(exc.response)
            if code not in CONTENT_REJECTIONS:
                raise  # Every later message would meet this failure too.
            rejected.add(digest)
            outcomes[code] += 1
        else:
            outcomes["sent"] += 1
    return outcomes


def _is_busy(response: httpx.Response) -> bool:
    if response.status_code != 503:
        return False
    try:
        return response.json().get("code") == "busy"
    except ValueError:
        return True  # Uvicorn and proxies refuse excess connections without a JSON body.


def submit(
    client: httpx.Client, item: WebInput | MailInput | UrlInput, *, attempts: int = 60
) -> httpx.Response:
    """Send one notice and return the answer, waiting while the service is busy.

    A 503 without a JSON body also counts as busy.
    Wait for Retry-After seconds, five by default and at most one minute. Other
    failures, and a service busy on every attempt, raise HTTPStatusError.
    """
    payload = item.model_dump(mode="json")
    if isinstance(item, WebInput):
        payload["preserve_extractor"] = True
    for attempt in range(1, attempts + 1):
        response = client.post("/v1/notices", json=payload)
        if not _is_busy(response) or attempt == attempts:
            break
        delay = response.headers.get("retry-after", "")
        time.sleep(min(int(delay), 60) if delay.isdecimal() else 5)
    response.raise_for_status()
    return response


def service_address(url: str) -> str:
    """Return the service origin without a trailing slash.

    Raise ValueError for an address with other parts, or for plain HTTP to another
    computer, which would expose the login token.
    """
    try:
        parts = urlsplit(url)
        safe = parts.scheme == "https" or (
            parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1", "localhost"}
        )
        valid = bool(parts.hostname) and parts.port != 0
    except ValueError:
        safe = valid = False
    origin = url.rstrip("/")
    if not (safe and valid) or "@" in url or origin != f"{parts.scheme}://{parts.netloc}":
        raise ValueError("Use an HTTPS service address without a path, or HTTP on this computer")
    return origin


def sync_school(
    client: httpx.Client, source: str, seen: dict[str, tuple[int, datetime]]
) -> Counter[str]:
    """Submit new and changed notices of a followed school and count the outcomes.

    The service reads each page again and extracts its tasks on the team worker only.
    `seen` keeps the version handled for each notice, and the timeline recognizes
    versions that an earlier run submitted. A notice without a usable result counts as
    handled. An unreadable page or an hourly limit leaves the notice for the next pass.
    Other failures, such as an offline worker, raise HTTPStatusError and end the pass.
    """
    response = client.get(f"/v1/sources/{source}/notices")
    response.raise_for_status()
    outcomes: Counter[str] = Counter()
    for row in reversed(response.json()):  # Listings start with the newest notice.
        item = SchoolNotice.model_validate(row)
        version = item.revision, item.changed_at
        if item.removed or seen.get(item.id) == version:
            continue
        page = UrlInput(kind="url", url=item.url, use_bamibert=True, worker_only=True)
        try:
            board = submit(client, page).json()
        except httpx.HTTPStatusError as exc:
            code = _error_code(exc.response)
            if code not in CONTENT_REJECTIONS | POSTPONED | {"page_rejected"}:
                raise
            outcomes[code] += 1
            if code in POSTPONED:
                continue
        else:
            outcomes["changed" if board["changed"] else "unchanged"] += 1
        seen[item.id] = version
    return outcomes
