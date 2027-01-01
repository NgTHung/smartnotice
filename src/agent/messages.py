"""Reduce one MIME message to the redacted fields that may leave the computer."""

import hashlib
import hmac
import re

from smartnotice.app.contracts import MAX_TEXT, MailUpload
from smartnotice.parsers.email import parse_email_details
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import FILTER_VERSION, PrivacyRules

from .errors import MailRejected

MAX_RAW_BYTES = 25 * 1024 * 1024

_PART_HEADER = r"(?:content-(?:type|transfer-encoding|disposition|id|description)|mime-version):"
_MIME_ENVELOPE = re.compile(
    rf"^[ \t]*(?:--[^\n]{{1,70}}|{_PART_HEADER}[^\n]*)\n(?:[ \t]*\n)*[ \t]*{_PART_HEADER}",
    re.IGNORECASE | re.MULTILINE,
)


def prepare_upload(raw: bytes, stream_key: bytes) -> MailUpload:
    """Parse and redact one message. Raise MailRejected when it has no usable text.

    Without a message ID the stream depends on the raw bytes, so the message is
    never linked to another one.
    """
    if len(raw) > MAX_RAW_BYTES:
        raise MailRejected("too_large")
    try:
        message = parse_email_details(raw, require_headers=True)
        privacy = PrivacyRules(personal_mail=True)
        privacy.learn(message.identities, message.text)
        text, count, _ = prepare_text(message.text, privacy)
    except (ValueError, LookupError):
        raise MailRejected("unreadable") from None
    if not text or _MIME_ENVELOPE.search(text):
        raise MailRejected("unreadable")
    if len(text) > MAX_TEXT:
        raise MailRejected("too_long")
    root = message.thread_key.encode("utf-8", "surrogateescape") if message.thread_key else raw
    return MailUpload(
        text=text,
        redaction_count=count,
        reference_date=message.reference_date,
        stream=hmac.new(stream_key, root, hashlib.sha256).hexdigest()[:32],
        parser_warnings=message.warnings[:20],
        filter_version=FILTER_VERSION,
    )
