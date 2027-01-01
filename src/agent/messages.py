"""Reduce one MIME message to the redacted fields that may leave the computer."""

import hashlib
import hmac
from datetime import date

from pydantic import Field
from smartnotice.app.contracts import Stream
from smartnotice.app.extraction import MAX_TEXT
from smartnotice.parsers.email import parse_email_details
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import FILTER_VERSION, PrivacyRules
from smartnotice.schemas import Record

from .errors import MailRejected

MAX_RAW_BYTES = 25 * 1024 * 1024


class MailUpload(Record):
    """Hold everything that an upload contains.

    `reference_date` comes from the mail header. `stream` is a keyed hash of the
    thread root, so only this computer can link it to a message ID. Automatic
    redaction does not find every identifier.
    """

    text: str = Field(min_length=1, max_length=MAX_TEXT, repr=False)
    redaction_count: int = Field(ge=0)
    reference_date: date | None
    stream: Stream
    parser_warnings: list[str]
    filter_version: int


def prepare_upload(raw: bytes, stream_key: bytes) -> MailUpload:
    """Parse and redact one message. Raise MailRejected when it has no usable text.

    Without a message ID the stream depends on the raw bytes, so the message is
    never linked to another one.
    """
    if len(raw) > MAX_RAW_BYTES:
        raise MailRejected("too_large")
    try:
        message = parse_email_details(raw)
        privacy = PrivacyRules(personal_mail=True)
        privacy.learn(message.identities, message.text)
        text, count, _ = prepare_text(message.text, privacy)
    except (ValueError, LookupError):
        raise MailRejected("unreadable") from None
    if not text:
        raise MailRejected("unreadable")
    if len(text) > MAX_TEXT:
        raise MailRejected("too_long")
    root = message.thread_key.encode("utf-8", "surrogateescape") if message.thread_key else raw
    return MailUpload(
        text=text,
        redaction_count=count,
        reference_date=message.reference_date,
        stream=hmac.new(stream_key, root, hashlib.sha256).hexdigest()[:32],
        parser_warnings=message.warnings,
        filter_version=FILTER_VERSION,
    )
