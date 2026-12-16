"""Poll explicit operator-selected sources from a local client."""

import base64
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path

import httpx
from smartnotice.collectors.web import WebCollector
from smartnotice.parsers.email import parse_email_details
from smartnotice.parsers.html import parse_html

from .contracts import MailInput, WebInput


class WebWatcher(WebCollector):
    """Read an operator-selected page through the collector, rejecting off-origin redirects."""

    def __init__(self, client: httpx.Client, url: str, selector: str):
        super().__init__(client)
        self.url = url
        self.selector = selector
        self.allowed_origin = self.origin(url)

    def _allowed(self, url: str) -> None:
        if self.origin(url) != self.allowed_origin:
            raise ValueError("Redirect left the selected origin")
        super()._allowed(url)

    def snapshot(self) -> WebInput:
        """Fetch selected text without inferring publication time from polling time."""
        raw, _ = self.fetch(self.url)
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
