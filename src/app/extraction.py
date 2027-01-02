"""Prepare transient model inputs and extract the pipe-delimited demo format."""

import base64
import hashlib
import re
from collections.abc import Callable
from datetime import date

from pydantic import Field
from smartnotice.labeling.validation import validate_annotation
from smartnotice.parsers.email import parse_email_details
from smartnotice.preprocessing.dates import normalize_date
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import PrivacyRules
from smartnotice.preprocessing.text import segment_sentences
from smartnotice.schemas import Annotation, Argument, Event, Notice, Span

from .contracts import MAX_TEXT, MailInput, MailUpload, NoticeInput
from .errors import InvalidInput, NoEvents, model_errors


class _AppNotice(Notice):
    notice_title: str | None = Field(default=None, exclude=True, repr=False)


def prepare_title(value: str, privacy: PrivacyRules) -> str | None:
    """Return a single redacted display line of at most 512 characters, or None."""
    if not value.strip():
        return None
    text, _, _ = prepare_text(value, privacy)
    return " ".join(text.split())[:512] or None


Extractor = Callable[[Notice], Annotation]
MAX_EVENTS = 60
TIME_FIELDS = {"hạn": "DEADLINE", "bắt đầu": "START", "diễn ra": "EVENT_TIME"}
TIME_FIELD = re.compile(r"(Hạn|Bắt đầu|Diễn ra)\s+(.+)", re.I)
# The parser and the timeline share these words, so a field skipped as a status note
# always changes the event status or moves its date.
CANCEL_WORDS = "hủy|huỷ|bãi bỏ"
POSTPONE_WORDS = "tạm hoãn|hoãn|tạm dừng|dừng|dời|lùi|gia hạn|thông báo sau"
CANCELLED = re.compile(rf"\b(?:{CANCEL_WORDS})\b", re.I)
POSTPONED = re.compile(rf"\b(?:{POSTPONE_WORDS})\b", re.I)
STATUS_FIELD = re.compile(
    rf"(?:(?:sẽ|đã|bị|được|tạm) )*(?:{CANCEL_WORDS}|{POSTPONE_WORDS})\b.*|.*\bthông báo sau\b.*",
    re.I,
)
# An audience such as `Sinh viên đã hủy học phần` is not a status, so this wider
# form applies after the audience field only.
STATUS_NOTE = re.compile(rf".*\b(?:đã|bị|được|tạm) (?:{CANCEL_WORDS}|{POSTPONE_WORDS})\b.*", re.I)
DEADLINE_WORD = re.compile(r"\bhạn\b", re.I)
# A date is new only after wording such as `sang`, `Dời lịch:` or `Gia hạn`. Without
# it, as in `Hoãn buổi ngày 20/12/2026`, the field may name the old date.
NEW_DATE = re.compile(
    r"(?:\b(?:sang|đến|tới|qua|vào)\b|\b(?:dời|lùi)\b[^\d:]*:|\bgia hạn\b).{0,25}?"
    r"(?<![\d.])(\d{1,2}[/-]\d{1,2}(?:[/-]\d{4})?|\d{1,2}\.\d{1,2}\.\d{4})(?!\d)",
    re.I,
)


class NoticeTooLong(ValueError):
    """Report prepared text above MAX_TEXT code points. Redaction can lengthen a text."""


def mail_stream(digest: str) -> str:
    """Name the stream of a single mail from the hash of its bytes."""
    return f"mail-{digest[:32]}"


def prepare_input(data: NoticeInput, *, synthetic: bool = False) -> Notice:
    """Normalize one transient input. Raise ValueError for an empty or oversized body.

    Web hashes cover submitted UTF-8 text. Email hashes cover original MIME bytes.
    Header identities and consent references stay outside the resulting Notice.
    """
    privacy = PrivacyRules(personal_mail=isinstance(data, MailInput))
    warnings = []
    if isinstance(data, MailInput):
        raw = base64.b64decode(data.eml, validate=True)
        message = parse_email_details(raw)
        privacy.learn(message.identities, message.text)
        body, reference, warnings = message.text, message.reference_date, message.warnings
        origin = "email_header"
    else:
        body, reference = data.text, data.reference_date
        raw = body.encode()
        origin = "published"
    text, count, links = prepare_text(body, privacy)
    if not text:
        raise ValueError("Empty prepared notice")
    if len(text) > MAX_TEXT:
        raise NoticeTooLong("The prepared notice is too long")
    digest = hashlib.sha256(raw).hexdigest()
    stream = data.stream or mail_stream(digest)
    return _AppNotice(
        notice_title=prepare_title(message.subject, privacy)
        if isinstance(data, MailInput)
        else None,
        doc_id=digest[:20],
        raw_sha256=digest,
        source_type=data.kind,
        source_ref=f"session:{digest}",
        reference_date=reference,
        reference_date_origin=origin if reference else "missing",
        text=text,
        redaction_count=count,
        attachments=links,
        sentences=segment_sentences(text),
        group_id=hashlib.sha256(stream.encode()).hexdigest()[:20],
        synthetic=synthetic,
        parser_warnings=warnings,
    )


def prepare_mail(upload: MailUpload) -> Notice:
    """Redact an agent upload again and hash the received UTF-8 text.

    Offsets refer to the prepared text. Raise InvalidInput if it is empty or exceeds
    MAX_TEXT characters after preparation.
    """
    text, count, links = prepare_text(upload.text, PrivacyRules(personal_mail=True))
    if not text or len(text) > MAX_TEXT:
        raise InvalidInput()
    digest = hashlib.sha256(upload.text.encode()).hexdigest()
    return _AppNotice(
        notice_title=prepare_title(upload.notice_title or "", PrivacyRules(personal_mail=True)),
        doc_id=digest[:20],
        raw_sha256=digest,
        source_type="email",
        source_ref=f"session:{digest}",
        reference_date=upload.reference_date,
        reference_date_origin="email_header" if upload.reference_date else "missing",
        text=text,
        redaction_count=upload.redaction_count + count,
        attachments=links,
        sentences=segment_sentences(text),
        group_id=hashlib.sha256(upload.stream.encode()).hexdigest()[:20],
        parser_warnings=upload.parser_warnings,
    )


def run_extractor(extract: Extractor, notice: Notice) -> Annotation:
    """Return validated events, or raise a tracker error naming the failure.

    Offsets, evidence links and time metadata follow the data contract. A notice
    without events raises NoEvents. More than MAX_EVENTS raises InvalidInput.
    """
    with model_errors():
        annotation = extract(notice)
        if not isinstance(annotation, Annotation):
            raise TypeError("Expected an Annotation")
        validate_annotation(annotation, notice)
    if not annotation.events:
        raise NoEvents("No task was found in this notice")
    if len(annotation.events) > MAX_EVENTS:
        raise InvalidInput(f"A notice can hold at most {MAX_EVENTS} tasks")
    return annotation


def _parse_day(value: str, reference: date | None) -> tuple[date | None, bool]:
    # The shared parser reads `/` and `-`; notices also write 15.01.2027.
    return normalize_date(re.sub(r"(?<=\d)\.(?=\d)", "/", value), reference)


def _is_status(value: str, index: int) -> bool:
    if STATUS_FIELD.fullmatch(value):
        return True
    if TIME_FIELD.fullmatch(value):
        # `Hạn nộp được gia hạn đến 30/12/2026` moves a date that `Hạn` alone cannot read.
        return bool(POSTPONED.search(value) and NEW_DATE.search(value))
    return (
        index > 1
        and not value.casefold().startswith(("nếu ", "hồ sơ "))
        and STATUS_NOTE.fullmatch(value) is not None
    )


def extract_demo(notice: Notice) -> Annotation:
    """Read one action per line with optional audience, date, status and channel fields.

    `Hạn`, `Bắt đầu` and `Diễn ra` fields become `DEADLINE`, `START` and
    `EVENT_TIME` arguments. A field such as `Tạm hoãn` or `Hủy` stays in the
    sentence without a span. A status field that names its new date becomes an
    argument instead: `DEADLINE` for wording such as `Gia hạn đến 27/12/2026`, and
    `EVENT_TIME` for wording such as `Hoãn sang 27/12/2026`. Each line must fit a single
    prepared sentence. Reject malformed fields instead of silently treating arbitrary
    prose as a model prediction. Raise InvalidInput when a line does not follow the
    format.
    """
    spans, events = [], []
    for sentence in notice.sentences:
        fields = sentence.text.split("|")
        if len(fields) < 2 or any(not f.strip() for f in fields):
            raise InvalidInput
        offset = sentence.start
        args = []
        action = f"s{len(spans)}"
        for index, field in enumerate(fields):
            value = field.strip()
            start = offset + field.index(value)
            offset += len(field) + 1
            span_id = f"s{len(spans)}"
            time = TIME_FIELD.fullmatch(value)
            if index == 0:
                label = "ACTION"
            elif _is_status(value, index):
                moved = None if CANCELLED.search(value) else NEW_DATE.search(value)
                if moved is None:
                    continue
                label = "TIME"
                start += moved.start(1)
                # `Gia hạn` and `dời hạn` name a deadline; the timeline places other dates.
                role = "DEADLINE" if DEADLINE_WORD.search(value) else "EVENT_TIME"
                value = moved.group(1)
                day, inferred = _parse_day(value, notice.reference_date)
                args.append(
                    Argument(span_id=span_id, role=role, normalized_date=day, inferred=inferred)
                )
            elif time:
                label = "TIME"
                role = TIME_FIELDS[time.group(1).casefold()]
                start += time.start(2)
                value = time.group(2)
                day, inferred = _parse_day(value, notice.reference_date)
                args.append(
                    Argument(span_id=span_id, role=role, normalized_date=day, inferred=inferred)
                )
            else:
                label = (
                    "AUDIENCE"
                    if index == 1
                    else "CONDITION"
                    if value.casefold().startswith("nếu ")
                    else "DOCUMENT"
                    if value.casefold().startswith("hồ sơ ")
                    else "CHANNEL"
                )
                args.append(Argument(span_id=span_id))
            spans.append(
                Span(span_id=span_id, label=label, text=value, start=start, end=start + len(value))
            )
        events.append(
            Event(
                event_id=f"e{len(events)}",
                action_span_id=action,
                arguments=args,
                evidence_sentence_ids=[sentence.sentence_id],
            )
        )
    return Annotation(doc_id=notice.doc_id, annotator_id="demo-format", spans=spans, events=events)
