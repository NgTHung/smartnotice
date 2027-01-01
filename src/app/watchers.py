"""Poll explicit operator-selected sources from a local client."""

import base64
import time
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path

import httpx
from smartnotice.collectors.web import WebCollector
from smartnotice.parsers.email import parse_email_details
from smartnotice.parsers.html import parse_html

from .contracts import MailInput, NoticeInput, WebInput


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


def mail_snapshots(directory: Path, consent_ref: str) -> Iterator[MailInput]:
    """Yield consent-covered local .eml files in modification order.

    Hash the thread root for revision matching. Without a root, isolate each
    message by content. Reject oversized messages and links outside the folder.
    """
    if not consent_ref.strip() or not directory.is_dir():
        raise ValueError("Select a consent-covered mail directory")
    paths = sorted(directory.glob("*.eml"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError("Only regular local mail files are supported")
        with path.open("rb") as file:
            raw = file.read(525001)
        if len(raw) > 525000:
            raise ValueError("Mail exceeds the demo size limit")
        root = parse_email_details(raw).thread_key
        stream = sha256(root.encode() if root else raw).hexdigest()[:20]
        yield MailInput(
            kind="email", stream=stream, eml=base64.b64encode(raw).decode(), consent_ref=consent_ref
        )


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
