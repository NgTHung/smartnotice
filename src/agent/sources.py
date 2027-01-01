"""List and read mail from one folder or label without changing it."""

import base64
import imaplib
import re
import ssl
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from .errors import AgentError, MailRejected, SourceUnavailable
from .messages import MAX_RAW_BYTES

GMAIL_HOST = "imap.gmail.com"
TIMEOUT_SECONDS = 30
# strftime would translate the month names that IMAP expects in English.
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_GMAIL_BUSY = re.compile(r"\[(?:UNAVAILABLE|THROTTLED|INUSE|SERVERBUG|LIMIT)\]", re.IGNORECASE)


@dataclass(frozen=True)
class MailItem:
    """Name one message by a hash and read its MIME bytes on demand.

    `read` raises MailRejected for message failures and SourceUnavailable for outages.
    """

    key: str
    read: Callable[[], bytes] = field(repr=False)
    filename: str | None = None


class MailSource(Protocol):
    """Open one mail folder as a context manager and list it, oldest message first."""

    def __enter__(self) -> "MailSource": ...

    def __exit__(self, *_: object) -> None: ...

    def items(self) -> Iterator[MailItem]: ...

    def total(self) -> int:
        """Count all messages, including those from before the start date."""
        ...


def _key(*parts: object) -> str:
    return sha256("\0".join(map(str, parts)).encode("utf-8", "surrogateescape")).hexdigest()


class FolderSource:
    """Read the .eml files of one directory that were modified on or after `since`."""

    def __init__(self, directory: Path, since: date):
        self.directory = directory
        self.since = since

    def __enter__(self) -> "FolderSource":
        if not self.directory.is_dir():
            raise AgentError("The connected mail folder does not exist")
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def items(self) -> Iterator[MailItem]:
        """List files by modification time. A changed file gets a new key."""
        start = datetime.combine(self.since, datetime.min.time()).timestamp()
        files = []
        for path in self.directory.glob("*.eml"):
            if path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            if stat.st_mtime >= start:
                files.append((stat.st_mtime_ns, path.name, stat.st_size, path))
        for modified, name, size, path in sorted(files):
            yield MailItem(_key(name, size, modified), lambda path=path: self._read(path), name)

    def total(self) -> int:
        """Count the .eml files, including those from before the start date."""
        return sum(p.is_file() and not p.is_symlink() for p in self.directory.glob("*.eml"))

    @staticmethod
    def _read(path: Path) -> bytes:
        try:
            with path.open("rb") as file:
                return file.read(MAX_RAW_BYTES + 1)
        except OSError:
            # Another program can hold the file for a moment while it writes it.
            raise MailRejected("file_unavailable", final=False) from None


def connect_gmail() -> imaplib.IMAP4:
    """Open a TLS connection to Gmail and verify its certificate."""
    # imaplib does not verify certificates unless it receives a context.
    return imaplib.IMAP4_SSL(
        GMAIL_HOST, ssl_context=ssl.create_default_context(), timeout=TIMEOUT_SECONDS
    )


def encode_label(label: str) -> str:
    """Quote a mailbox name in the modified UTF-7 of RFC 3501, section 5.1.3."""
    if not label or any(ord(char) < 32 or ord(char) == 127 for char in label):
        raise AgentError("Enter a label name without control characters")

    def encode(match: re.Match) -> str:
        if match.group() == "&":
            return "&-"
        encoded = base64.b64encode(match.group().encode("utf-16-be")).decode()
        return "&" + encoded.rstrip("=").replace("/", ",") + "-"

    name = re.sub(r"&|[^\x20-\x7e]+", encode, label)
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _check_gmail_busy(*responses: object) -> None:
    if any(_GMAIL_BUSY.search(str(response)) for response in responses):
        raise SourceUnavailable("Gmail is busy. Try again later") from None


class GmailSource:
    """Read one Gmail label over IMAP with an app password.

    The label is opened read-only and bodies are fetched with PEEK, so messages
    keep their unread state. Messages that arrived before `since` are not listed.
    """

    def __init__(
        self,
        address: str,
        password: str,
        label: str,
        since: date,
        *,
        connect: Callable[[], imaplib.IMAP4] | None = None,
    ):
        self._address = address
        self._password = password
        self.label = label
        self.since = since
        self._open = connect or connect_gmail
        self._client: imaplib.IMAP4 | None = None
        self._total = 0

    def __enter__(self) -> "GmailSource":
        mailbox = encode_label(self.label)
        try:
            self._client = self._open()
            try:
                self._client.login(self._address, self._password)
            except imaplib.IMAP4.error as exc:
                _check_gmail_busy(exc)
                if isinstance(exc, imaplib.IMAP4.abort):
                    raise
                raise AgentError(
                    "Gmail refused the login. Check the address and the app password"
                ) from None
            try:
                status, data = self._client.select(mailbox, readonly=True)
            except imaplib.IMAP4.error as exc:
                _check_gmail_busy(exc)
                raise
            if status != "OK":
                _check_gmail_busy(*data)
                raise AgentError("Gmail has no such label, or it is hidden from IMAP")
            self._total = int(data[0] or 0)
        except (OSError, imaplib.IMAP4.error):
            self.__exit__()
            raise SourceUnavailable("Could not reach Gmail. Try again later") from None
        except AgentError:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.logout()
            except (OSError, imaplib.IMAP4.error):
                pass

    def _command(self, *args: str) -> list:
        try:
            status, data = self._client.uid(*args)
        except (OSError, imaplib.IMAP4.error):
            raise SourceUnavailable("The connection to Gmail was lost. Try again later") from None
        if status != "OK":
            raise SourceUnavailable("Gmail refused to list or read the label. Try again later")
        return data

    def items(self) -> Iterator[MailItem]:
        """List messages in the order in which they received the label."""
        validity = self._client.response("UIDVALIDITY")[1][0]
        since = f"{self.since.day:02d}-{MONTHS[self.since.month - 1]}-{self.since.year}"
        found = self._command("SEARCH", "SINCE", since)
        for uid in sorted({int(uid) for line in found if line for uid in line.split()}):
            yield MailItem(
                _key("gmail", self._address, self.label, validity, uid),
                lambda uid=uid: self._read(uid),
            )

    def total(self) -> int:
        """Count the messages in the label when it was opened."""
        return self._total

    def _fetch(self, uid: int, what: str) -> Iterator[tuple[bytes, bytes | None]]:
        """Yield the line and the literal, if any, of each answer about `uid`.

        A server may add FETCH lines that nobody asked for, for example when the
        flags of a message change (RFC 3501, section 7). Callers must check that an
        answer holds the item they requested.
        """
        parts = iter(self._command("FETCH", str(uid), what))
        for part in parts:
            line, literal = part if isinstance(part, tuple) else (part or b"", None)
            if literal is not None:
                # imaplib returns the rest of the line separately, and it can hold the UID.
                line += next(parts, b"")
            if re.search(rb"\bUID %d\b" % uid, line):
                yield line, literal

    def _read(self, uid: int) -> bytes:
        for line, _ in self._fetch(uid, "(RFC822.SIZE)"):
            if size := re.search(rb"\bRFC822\.SIZE (\d+)", line):
                break
        else:
            # A message that really left the label is not listed in the next pass.
            raise MailRejected("gone", final=False)
        if int(size[1]) > MAX_RAW_BYTES:
            raise MailRejected("too_large")
        for line, literal in self._fetch(uid, "(BODY.PEEK[])"):
            if literal is not None and b"BODY[]" in line:
                return literal
        raise MailRejected("gone", final=False)
