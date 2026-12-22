"""Prepare transient model inputs and extract the pipe-delimited demo format."""

import base64
import hashlib
import re
from collections.abc import Callable

from smartnotice.labeling.validation import validate_annotation
from smartnotice.parsers.email import parse_email_details
from smartnotice.preprocessing.dates import normalize_date
from smartnotice.preprocessing.pipeline import prepare_text
from smartnotice.preprocessing.privacy import PrivacyRules
from smartnotice.preprocessing.text import segment_sentences
from smartnotice.schemas import Annotation, Argument, Event, Notice, Span

from .contracts import MailInput, NoticeInput
from .errors import InvalidInput, NoEvents, model_errors

Extractor = Callable[[Notice], Annotation]
MAX_EVENTS = 60


def prepare_input(data: NoticeInput, *, synthetic: bool = False) -> Notice:
    """Normalize one transient input and reject empty or oversized prepared bodies.

    Web hashes cover submitted UTF-8 text. Email hashes cover original MIME bytes.
    Header identities and consent references stay outside the resulting Notice.
    """
    privacy = PrivacyRules()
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
    if not text or len(text) > 16000:
        raise ValueError("Invalid prepared notice length")
    digest = hashlib.sha256(raw).hexdigest()
    return Notice(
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
        group_id=hashlib.sha256(data.stream.encode()).hexdigest()[:20],
        synthetic=synthetic,
        parser_warnings=warnings,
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


def extract_demo(notice: Notice) -> Annotation:
    """Read one action per line with optional audience, deadline and channel fields.

    Each line must fit a single prepared sentence. Reject malformed fields instead
    of silently treating arbitrary prose as a model prediction. Raise InvalidInput
    when a line does not follow the format.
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
            if index == 0:
                label = "ACTION"
            elif re.fullmatch(r"Hạn\s+.+", value, re.I):
                label = "TIME"
                value = value.split(maxsplit=1)[1]
                start += field.strip().index(value)
                day, inferred = normalize_date(value, notice.reference_date)
                args.append(
                    Argument(
                        span_id=span_id, role="DEADLINE", normalized_date=day, inferred=inferred
                    )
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
