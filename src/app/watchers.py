"""Poll explicit operator-selected sources from a local client."""

import base64
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from hashlib import sha256
from pathlib import Path

import httpx
from smartnotice.collectors.web import WebCollector
from smartnotice.parsers.email import parse_email_details
from smartnotice.parsers.html import parse_html

from .contracts import MailInput, NoticeInput, WebInput

MAX_MAIL_BYTES = 525000
CONTENT_REJECTIONS = {
    "invalid_input",
    "no_events",
    "too_large",
    "conflict",
    "model_invalid_output",
    "extraction_timeout",
}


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


def _rejection(response: httpx.Response) -> str | None:
    # Every later message would meet the other failures too, so they end the pass.
    try:
        code = response.json().get("code")
    except (ValueError, AttributeError):
        return None
    return code if code in CONTENT_REJECTIONS else None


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
            code = _rejection(exc.response)
            if code is None:
                raise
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


def submit(client: httpx.Client, item: NoticeInput, *, attempts: int = 60) -> None:
    """Send one snapshot, waiting and resending it while the service is busy.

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
