"""Parse source dates and threads around the adapted Data Email MIME cleaner."""

import re
from codecs import BOM_UTF8
from dataclasses import dataclass, field
from datetime import date
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime

from smartnotice.parsers.boilerplate import remove_boilerplate
from smartnotice.parsers.mime import extract_content
from smartnotice.parsers.thread import split_thread

_EXPORT_BLANK_LINES = re.compile(rb"\A(?:[ \t]*(?:\r\n|\r|\n))+")
_MAIL_HEADERS = {
    "bcc",
    "cc",
    "content-disposition",
    "content-transfer-encoding",
    "content-type",
    "date",
    "from",
    "in-reply-to",
    "message-id",
    "mime-version",
    "received",
    "references",
    "reply-to",
    "return-path",
    "sender",
    "subject",
    "to",
}


class EmptyEmailBodyError(ValueError):
    """Report a source with no usable text MIME body, without exposing content."""


class MalformedHeaderError(ValueError):
    """Report an address header that cannot be parsed, without exposing content."""


@dataclass
class ParsedEmail:
    """Keep decoded content and private header identities local to preparation.

    Only warning codes may be persisted directly. Hash the thread key and redact
    text before export; identities must never be included in prepared records.
    """

    text: str = field(repr=False)
    reference_date: date | None
    thread_key: str | None = field(repr=False)
    identities: list[tuple[str, str]] = field(repr=False)
    warnings: list[str]


def parse_email(raw: bytes) -> tuple[str, date | None, str | None]:
    """Return body, local send date, and a thread key for later hashing.

    Attachments and quoted contributions are excluded. HTML is used when a
    plain body is absent or blank. Missing/invalid dates stay None.
    The thread key is sensitive metadata and must not be stored un-hashed.
    """
    parsed = parse_email_details(raw)
    return parsed.text, parsed.reference_date, parsed.thread_key


def parse_email_details(raw: bytes, *, require_headers: bool = False) -> ParsedEmail:
    """Decode one contribution plus private metadata and safe MIME warning codes.

    Missing From headers are accepted. No text MIME body and an address header that
    cannot be parsed raise ValueError; quote-only messages have an empty contribution
    for the caller to reject. A Message-ID that cannot be parsed gives a warning and no
    thread key. Other broken headers can raise LookupError. With require_headers,
    skip an export's UTF-8 BOM and leading blank lines and reject a missing mail envelope.
    """
    if require_headers:
        raw = _EXPORT_BLANK_LINES.sub(b"", raw.removeprefix(BOM_UTF8), count=1)
    message = BytesParser(policy=policy.default).parsebytes(raw)
    if require_headers and _MAIL_HEADERS.isdisjoint(name.lower() for name in message.keys()):
        raise MalformedHeaderError("Email has no usable header block")
    warnings: list[str] = []
    text = extract_content(message, warnings)
    if not text:
        raise EmptyEmailBodyError("Email has no text body")
    identities = []
    for key in ("From", "To", "Cc", "Bcc", "Reply-To"):
        try:
            headers = message.get_all(key, [])
        except (AttributeError, NameError):
            # The standard library fails this way on headers such as `Cc: a@[1.2.3`.
            # Without the header its names stay unknown to redaction, so reject the mail.
            raise MalformedHeaderError("Email has a malformed address header") from None
        for header in headers:
            for address in getattr(header, "addresses", ()):
                if address.username and address.domain:
                    identities.append((address.addr_spec, address.display_name))
    # Attribution is used only to separate contributions; it is never exported.
    text = remove_boilerplate(split_thread(text, "")[0].body)
    warnings.extend(
        f"mime_defect:{name}"
        for name in sorted(
            {type(defect).__name__ for part in message.walk() for defect in part.defects}
        )
    )
    if "\ufffd" in text:
        warnings.append("replacement_character_in_content")
    reference_date = None
    if message.get("Date"):
        try:
            reference_date = parsedate_to_datetime(str(message["Date"])).date()
        except (ValueError, TypeError, OverflowError):
            pass
    refs = re.findall(
        r"<[^<>]+>", str(message.get("References") or message.get("In-Reply-To") or "")
    )
    if refs:
        thread_key = refs[0]
    else:
        try:
            thread_key = str(message.get("Message-ID") or "") or None
        except (AttributeError, NameError):
            # The same standard library failure as above. This header holds no names for
            # redaction, so the message stays usable without a thread.
            thread_key = None
            warnings.append("malformed_message_id")
    return ParsedEmail(text, reference_date, thread_key, identities, list(dict.fromkeys(warnings)))
