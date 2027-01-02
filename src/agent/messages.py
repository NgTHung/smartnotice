"""Reduce one MIME message to the redacted fields that may leave the computer."""

import hashlib
import hmac
import os
import re

from smartnotice.app.contracts import MAX_TEXT, MailUpload
from smartnotice.app.extraction import prepare_title
from smartnotice.parsers.email import parse_email_details
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import FILTER_VERSION, PrivacyRules

from .errors import MailRejected

MAX_RAW_BYTES = 25 * 1024 * 1024
# Mail programs break base64 into lines of 76 characters.
_BASE64_LINES = re.compile(r"^[A-Za-z0-9+/]{76}\n[A-Za-z0-9+/]+={0,2}$", re.MULTILINE)


def send_mail_title() -> bool:
    """Return whether this agent requests consent to include redacted subjects."""
    return os.getenv("SMARTNOTICE_SEND_MAIL_TITLE") == "1"


def prepare_upload(raw: bytes, stream_key: bytes) -> MailUpload:
    """Parse and redact one message. Raise MailRejected when it has no usable text.

    Without a message ID the stream depends on the raw bytes, so the message is
    never linked to another one.
    """
    if len(raw) > MAX_RAW_BYTES:
        raise MailRejected("too_large")
    try:
        message = parse_email_details(raw, require_headers=True)
        if _BASE64_LINES.search(message.text):
            # Redaction cannot read text whose encoding header was lost.
            raise MailRejected("unreadable")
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
        notice_title=(prepare_title(message.subject, privacy) if send_mail_title() else None),
        redaction_count=count,
        reference_date=message.reference_date,
        stream=hmac.new(stream_key, root, hashlib.sha256).hexdigest()[:32],
        parser_warnings=message.warnings[:20],
        filter_version=FILTER_VERSION,
    )
