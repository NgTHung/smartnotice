"""Convert annotations to ViT5 text targets and resolve generated quotes to source offsets.

A target lists the events and remaining spans of one sentence window. T5 sentinel tokens
separate its parts because they never occur in notice text and ViT5 knows them::

    <extra_id_0> việc: nộp học phí <extra_id_1> hạn: 20/11 <extra_id_3> 2
    <extra_id_2> đối tượng: Sinh viên K24

``<extra_id_0>`` opens an event, ``<extra_id_1>`` separates its fields, ``<extra_id_2>``
holds one span outside the window's events, and ``<extra_id_3> k`` selects the k-th
match of a repeated quote. An empty target means the window has no spans. Keys are short
Vietnamese words (``KEYS``); TIME arguments use their role key.

Each value quotes the window text. A quote matches when its words occur in order with any
whitespace run between them, because the tokenizer does not preserve newlines or repeated
spaces. Each ``<unk>`` in a quote stands for one or more non-space characters the
tokenizer cannot represent, and ``...`` also matches ``…``, which the tokenizer
normalizes. No other approximate matching is applied: an unmatched quote
is rejected and counted. Offsets are half-open Python code point positions in
``Notice.text``.
"""

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, fields

from smartnotice.schemas import Annotation, Notice

SPAN_LABELS = ("ACTION", "TIME", "AUDIENCE", "CONDITION", "CHANNEL", "DOCUMENT")
TIME_ROLES = ("START", "DEADLINE", "EVENT_TIME")
EVENT_MARK = "<extra_id_0>"
FIELD_MARK = "<extra_id_1>"
SPAN_MARK = "<extra_id_2>"
OCCURRENCE_MARK = "<extra_id_3>"
UNKNOWN = "<unk>"
EMPTY_TARGET = ""
# Event fields use roles for TIME; span fields use labels. Both map from the same words.
KEYS = {
    "ACTION": "việc",
    "START": "bắt đầu",
    "DEADLINE": "hạn",
    "EVENT_TIME": "thời gian",
    "TIME": "thời gian",
    "AUDIENCE": "đối tượng",
    "CONDITION": "điều kiện",
    "CHANNEL": "kênh",
    "DOCUMENT": "giấy tờ",
}
EVENT_KEYS = {KEYS[name]: name for name in ("ACTION", *TIME_ROLES, *SPAN_LABELS[2:])}
SPAN_KEYS = {KEYS[name]: name for name in SPAN_LABELS}

type SpanKey = tuple[int, int, str]
type LinkKey = tuple[SpanKey, SpanKey, str]

_SEGMENT = re.compile(f"({re.escape(EVENT_MARK)}|{re.escape(SPAN_MARK)})")
_CONTROL = re.compile(r"</s>|<pad>")


HEADER_SEPARATOR = "\n"


@dataclass(frozen=True)
class Window:
    """Identify consecutive sentences ``[first, stop)`` of a notice and their text interval.

    A window may carry a header: the notice's leading sentences ``[0, header_stop)``,
    whose text ``[header_start, header_end)`` precedes the window text, separated by
    ``HEADER_SEPARATOR``. The header lets an event cite a title or audience line that
    lies outside the window. ``header_stop == 0`` means no header.
    """

    first: int
    stop: int
    start: int
    end: int
    header_stop: int = 0
    header_start: int = 0
    header_end: int = 0

    @property
    def header_length(self) -> int:
        """Characters of header text before the separator; 0 without a header."""
        return self.header_end - self.header_start if self.header_stop else 0

    def to_document(self, start: int, end: int) -> tuple[int, int] | None:
        """Map a window-text interval to document offsets; None if it spans the separator."""
        length = self.header_length
        if not self.header_stop:
            return start + self.start, end + self.start
        if end <= length:
            return start + self.header_start, end + self.header_start
        shift = length + len(HEADER_SEPARATOR)
        if start >= shift:
            return start - shift + self.start, end - shift + self.start
        return None

    def to_window(self, start: int, end: int) -> tuple[int, int] | None:
        """Map document offsets inside the header or body to window-text offsets."""
        if self.start <= start and end <= self.end:
            shift = self.header_length + len(HEADER_SEPARATOR) if self.header_stop else 0
            return start - self.start + shift, end - self.start + shift
        if self.header_stop and self.header_start <= start and end <= self.header_end:
            return start - self.header_start, end - self.header_start
        return None

    def in_header(self, start: int, end: int) -> bool:
        """Return whether document offsets lie in the header, not in the body."""
        return (
            bool(self.header_stop)
            and self.header_start <= start
            and end <= self.header_end
            and not (self.start <= start and end <= self.end)
        )


@dataclass
class ParseStats:
    """Count generated fields and every reason a field was not accepted as evidence."""

    windows: int = 0
    empty_windows: int = 0
    events: int = 0
    fields: int = 0
    accepted_fields: int = 0
    malformed_segments: int = 0
    invalid_fields: int = 0
    unresolved_quotes: int = 0
    ambiguous_quotes: int = 0
    cross_sentence_spans: int = 0
    events_without_action: int = 0
    confidence_mismatches: int = 0

    def add(self, other: "ParseStats") -> None:
        """Accumulate another counter in place."""
        for item in fields(self):
            setattr(self, item.name, getattr(self, item.name) + getattr(other, item.name))

    def as_dict(self) -> dict[str, int]:
        """Return the counters as a JSON-serializable mapping."""
        return {item.name: getattr(self, item.name) for item in fields(self)}


@dataclass
class Prediction:
    """Hold typed document-offset spans and directed ACTION-to-argument links.

    ``confidence`` maps a span or link to the highest confidence of the generated fields
    that produced it; it stays empty when outputs were parsed without confidences.
    """

    spans: set[SpanKey] = field(default_factory=set)
    links: set[LinkKey] = field(default_factory=set)
    confidence: dict[SpanKey | LinkKey, float] = field(default_factory=dict)

    def note(self, key: SpanKey | LinkKey, value: float | None) -> None:
        """Record a confidence for a span or link, keeping the highest value."""
        if value is not None:
            self.confidence[key] = max(value, self.confidence.get(key, 0.0))


def header_sentences(notice: Notice, count_tokens: Callable[[str], int], limit: int) -> int:
    """Return how many leading sentences fit in ``limit`` tokens (0 when none fit)."""
    sentences = notice.sentences
    stop = 0
    while stop < len(sentences):
        text = notice.text[sentences[0].start : sentences[stop].end]
        if count_tokens(text) > limit:
            break
        stop += 1
    return stop


def build_windows(
    notice: Notice,
    count_tokens: Callable[[str], int],
    max_tokens: int,
    overlap: int = 1,
    header_tokens: int = 0,
) -> list[Window]:
    """Pack consecutive sentences into windows of at most ``max_tokens`` tokens.

    ``count_tokens`` measures window text without any task prefix, so callers subtract
    the prefix and end-of-sequence tokens from the model limit. A single sentence longer
    than the budget forms its own window and is truncated later by the tokenizer.
    Consecutive windows share ``overlap`` sentences. A notice without sentences has no
    windows.

    With ``header_tokens``, every window that does not start at the first sentence gets
    a header of the leading sentences that fit in ``header_tokens`` (only those before
    the window), and its body budget shrinks by the header and separator tokens.
    """
    if max_tokens < 1 or overlap < 0 or header_tokens < 0:
        raise ValueError("max_tokens must be positive; overlap and header non-negative")
    sentences = notice.sentences
    lead = header_sentences(notice, count_tokens, header_tokens) if header_tokens else 0
    windows: list[Window] = []
    first = 0
    while first < len(sentences):
        header_stop = min(lead, first)
        budget = max_tokens
        if header_stop:
            header = notice.text[sentences[0].start : sentences[header_stop - 1].end]
            budget = max(1, max_tokens - count_tokens(header) - 1)
        stop = first + 1
        while stop < len(sentences):
            text = notice.text[sentences[first].start : sentences[stop].end]
            if count_tokens(text) > budget:
                break
            stop += 1
        bounds = (sentences[first].start, sentences[stop - 1].end)
        if header_stop:
            header_bounds = (sentences[0].start, sentences[header_stop - 1].end)
            windows.append(Window(first, stop, *bounds, header_stop, *header_bounds))
        else:
            windows.append(Window(first, stop, *bounds))
        if stop == len(sentences):
            break
        first = max(stop - overlap, first + 1)
    return windows


def window_text(notice: Notice, window: Window) -> str:
    """Return the window's header (if any), separator, and exact body text."""
    body = notice.text[window.start : window.end]
    if not window.header_stop:
        return body
    return notice.text[window.header_start : window.header_end] + HEADER_SEPARATOR + body


def window_sentences(notice: Notice, window: Window) -> list:
    """Return the header and body sentences that a window's spans may lie in."""
    return [*notice.sentences[: window.header_stop], *notice.sentences[window.first : window.stop]]


def _literal(piece: str) -> str:
    # The tokenizer normalizes a horizontal ellipsis to three full stops.
    words = (re.escape(word).replace(r"\.\.\.", r"(?:\.\.\.|…)") for word in piece.split())
    return r"\s+".join(words)


def _pattern(quote: str) -> re.Pattern[str] | None:
    pieces = re.split(rf"\s*{re.escape(UNKNOWN)}\s*", quote.strip())
    if not any(piece.strip() for piece in pieces) and len(pieces) == 1:
        return None
    parts = []
    for index, piece in enumerate(pieces):
        if index:
            # One <unk> stands for unrepresentable characters; spacing around it may differ.
            left = r"\s*" if pieces[index - 1] else ""
            right = r"\s*" if piece else ""
            parts.append(rf"{left}\S+?{right}")
        parts.append(_literal(piece))
    return re.compile("".join(parts))


def find_quote(text: str, quote: str) -> list[tuple[int, int]]:
    """Return every, possibly overlapping, match of a quote in text.

    Whitespace runs in the quote match any whitespace run. ``<unk>`` matches one or more
    non-space characters with optional whitespace on either side, because decoding may
    add a space next to it. ``...`` also matches ``…``. Matches are ordered by start
    offset and never begin or end with whitespace introduced by ``<unk>``.
    """
    pattern = _pattern(quote)
    if pattern is None:
        return []
    matches = []
    position = 0
    while (match := pattern.search(text, position)) is not None:
        matches.append(match.span())
        position = match.start() + 1
    return matches


def gold_keys(annotation: Annotation) -> Prediction:
    """Return the typed spans and labeled links of an annotation in scorer key form."""
    by_id = {span.span_id: span for span in annotation.spans}
    spans = {(span.start, span.end, span.label) for span in annotation.spans}
    links = set()
    for event in annotation.events:
        action = by_id[event.action_span_id]
        for argument in event.arguments:
            span = by_id[argument.span_id]
            links.add(
                (
                    (action.start, action.end, action.label),
                    (span.start, span.end, span.label),
                    argument.role or span.label,
                )
            )
    return Prediction(spans, links)


@dataclass(frozen=True)
class Target:
    """A window target and the spans omitted because their quote cannot locate them."""

    text: str
    unquotable_spans: int = 0


def linearize(
    annotation: Annotation,
    notice: Notice,
    window: Window,
    surface: Callable[[str], str] | None = None,
) -> Target:
    """Serialize the evidence that lies wholly inside a window as a deterministic target.

    An event appears when its ACTION lies in the window body and keeps only arguments in
    the window, including its header. Other body spans, including arguments of events
    whose ACTION lies elsewhere, appear once as span fields; unused header spans are left
    to the windows whose body holds them. ``surface`` maps a quote to the form the model
    can emit (for example a tokenizer encode/decode round trip, which turns unknown
    characters into ``<unk>``); occurrence indices are counted on that form so that the
    parser selects the same match. A span whose quote cannot locate it is omitted and
    counted; when it is an ACTION, its in-window arguments become span fields.
    """
    text = window_text(notice, window)
    inside = {
        span.span_id: span
        for span in annotation.spans
        if window.to_window(span.start, span.end) is not None
    }

    def render(name: str, span_id: str) -> str | None:
        span = inside[span_id]
        quote = " ".join(span.text.split())
        if surface is not None:
            quote = " ".join(surface(quote).split())
        matches = find_quote(text, quote)
        position = window.to_window(span.start, span.end)
        if position not in matches:
            return None
        value = f"{KEYS[name]}: {quote}"
        if len(matches) > 1:
            value += f" {OCCURRENCE_MARK} {matches.index(position) + 1}"
        return value

    rendered = {}
    unquotable = set()
    for span_id, span in inside.items():
        rendered[span_id] = render(span.label, span_id)
        if rendered[span_id] is None:
            unquotable.add(span_id)
    events = sorted(
        (
            event
            for event in annotation.events
            if event.action_span_id in inside
            and event.action_span_id not in unquotable
            and not window.in_header(
                inside[event.action_span_id].start, inside[event.action_span_id].end
            )
        ),
        key=lambda event: (inside[event.action_span_id].start, inside[event.action_span_id].end),
    )
    emitted: set[str] = set(unquotable)
    segments = []
    for event in events:
        arguments = sorted(
            (
                argument
                for argument in event.arguments
                if argument.span_id in inside and argument.span_id not in unquotable
            ),
            key=lambda argument: (
                inside[argument.span_id].start,
                inside[argument.span_id].end,
                argument.role or inside[argument.span_id].label,
            ),
        )
        parts = [rendered[event.action_span_id]]
        parts += [
            render(argument.role or inside[argument.span_id].label, argument.span_id)
            for argument in arguments
        ]
        emitted.add(event.action_span_id)
        emitted.update(argument.span_id for argument in arguments)
        segments.append(f"{EVENT_MARK} " + f" {FIELD_MARK} ".join(parts))
    rest = sorted(
        (
            span
            for span_id, span in inside.items()
            if span_id not in emitted and not window.in_header(span.start, span.end)
        ),
        key=lambda span: (span.start, span.end, span.label),
    )
    segments += [f"{SPAN_MARK} {rendered[span.span_id]}" for span in rest]
    return Target(" ".join(segments) if segments else EMPTY_TARGET, len(unquotable))


def _field(raw: str, keys: dict[str, str]) -> tuple[str, str, int | None] | None:
    raw, _, occurrence = raw.partition(OCCURRENCE_MARK)
    for word in sorted(keys, key=len, reverse=True):
        if raw.startswith(f"{word}:"):
            quote = raw[len(word) + 1 :].strip()
            number = occurrence.strip()
            if not quote or (occurrence and not number.isdigit()):
                return None
            return keys[word], quote, int(number) if number else None
    return None


def _resolve(
    text: str,
    quote: str,
    occurrence: int | None,
    near: int | None,
    used: set[tuple[int, int]],
    stats: ParseStats,
) -> tuple[int, int] | None:
    matches = find_quote(text, quote)
    if not matches:
        stats.unresolved_quotes += 1
        return None
    if occurrence is not None:
        if not 1 <= occurrence <= len(matches):
            stats.unresolved_quotes += 1
            return None
        return matches[occurrence - 1]
    if len(matches) == 1:
        return matches[0]
    stats.ambiguous_quotes += 1
    if near is not None:
        return min(matches, key=lambda match: (abs(match[0] - near), match[0]))
    return next((match for match in matches if match not in used), matches[0])


def parse(
    output: str,
    notice: Notice,
    window: Window,
    stats: ParseStats,
    confidences: Sequence[float] | None = None,
) -> Prediction:
    """Resolve one generated target to document offsets, counting rejected fields.

    ``output`` is decoded text that keeps sentinel and ``<unk>`` tokens. Unknown keys,
    unmatched quotes, and spans crossing a sentence boundary are dropped. A repeated quote
    without an occurrence index resolves to the match nearest its event's ACTION, or to
    the first unused match for an ACTION or span field. Arguments of an event without a
    usable ACTION are kept as unlinked spans.

    ``confidences``, when given, holds one value per non-empty field in output order (see
    ``vit5_examples.field_confidences``). A span takes its field's value and a link the
    lower of its two fields. A list whose length differs from the field count is ignored
    and counted in ``stats.confidence_mismatches``.
    """
    output = unicodedata.normalize("NFC", _CONTROL.sub(" ", output)).strip()
    text = window_text(notice, window)
    sentences = window_sentences(notice, window)
    prediction = Prediction()
    used: set[tuple[int, int]] = set()
    stats.windows += 1
    if output == EMPTY_TARGET:
        stats.empty_windows += 1
        return prediction

    def accept(position: tuple[int, int], label: str, value: float | None) -> SpanKey | None:
        mapped = window.to_document(*position)
        if mapped is None:
            stats.cross_sentence_spans += 1
            return None
        start, end = mapped
        if not any(s.start <= start and end <= s.end for s in sentences):
            stats.cross_sentence_spans += 1
            return None
        used.add(position)
        stats.accepted_fields += 1
        key = (start, end, label)
        prediction.spans.add(key)
        prediction.note(key, value)
        return key

    pieces = _SEGMENT.split(output)
    total = sum(
        1 for marker_body in pieces[2::2] for raw in marker_body.split(FIELD_MARK) if raw.strip()
    )
    if confidences is not None and len(confidences) != total:
        stats.confidence_mismatches += 1
        confidences = None
    position_in_output = 0
    if pieces[0].strip():
        stats.malformed_segments += 1
    for marker, body in zip(pieces[1::2], pieces[2::2], strict=True):
        keys = SPAN_KEYS if marker == SPAN_MARK else EVENT_KEYS
        parsed = []
        for raw in body.split(FIELD_MARK):
            if not raw.strip():
                continue
            stats.fields += 1
            value = confidences[position_in_output] if confidences is not None else None
            position_in_output += 1
            item = _field(raw.strip(), keys)
            if item is None:
                stats.invalid_fields += 1
                continue
            parsed.append((*item, value))
        if marker == SPAN_MARK:
            for label, quote, occurrence, value in parsed:
                position = _resolve(text, quote, occurrence, None, used, stats)
                if position is not None:
                    accept(position, label, value)
            continue
        stats.events += 1
        action = None
        action_value = None
        arguments = parsed
        if parsed and parsed[0][0] == "ACTION":
            _, quote, occurrence, action_value = parsed[0]
            arguments = parsed[1:]
            position = _resolve(text, quote, occurrence, None, used, stats)
            if position is not None:
                action = accept(position, "ACTION", action_value)
        if action is None:
            stats.events_without_action += 1
        for name, quote, occurrence, value in arguments:
            if name == "ACTION":
                stats.invalid_fields += 1
                continue
            label = "TIME" if name in TIME_ROLES else name
            near = window.to_window(action[0], action[1])[0] if action else None
            position = _resolve(text, quote, occurrence, near, used, stats)
            if position is None:
                continue
            argument = accept(position, label, value)
            if argument is not None and action is not None:
                link = (action, argument, name)
                prediction.links.add(link)
                if value is not None and action_value is not None:
                    prediction.note(link, min(value, action_value))
    return prediction


def merge(predictions: Iterable[Prediction]) -> Prediction:
    """Union window predictions of one document."""
    merged = Prediction()
    for prediction in predictions:
        merged.spans |= prediction.spans
        merged.links |= prediction.links
        for key, value in prediction.confidence.items():
            merged.note(key, value)
    return merged


def filter_by_confidence(prediction: Prediction, span_min: float, link_min: float) -> Prediction:
    """Keep spans and links whose confidence reaches the thresholds.

    Items without a recorded confidence are kept. A link is dropped with either endpoint,
    so every kept link still joins two kept spans.
    """
    spans = {s for s in prediction.spans if prediction.confidence.get(s, 1.0) >= span_min}
    links = {
        link
        for link in prediction.links
        if link[0] in spans
        and link[1] in spans
        and prediction.confidence.get(link, 1.0) >= link_min
    }
    confidence = {k: v for k, v in prediction.confidence.items() if k in spans or k in links}
    return Prediction(spans, links, confidence)


def scorer_row(doc_id: str, prediction: Prediction) -> dict:
    """Return the prediction row read by the action-conditioned extraction scorer.

    ``stage_one_spans`` equals ``spans`` because ViT5 has no separate span stage.
    """
    spans = sorted([list(span) for span in prediction.spans])
    links = sorted([[list(a), list(b), role] for a, b, role in prediction.links])
    return {"doc_id": doc_id, "spans": spans, "stage_one_spans": spans, "links": links}
