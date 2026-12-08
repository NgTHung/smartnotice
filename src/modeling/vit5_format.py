"""Convert annotations to the ViT5 text format of the report and resolve generated events.

The source of a window holds the reference date and the window's sentences, each with a
window-local code ``@S1``, ``@S2``, ...::

    ngày tham chiếu: 2026-11-20
    @S1 Sinh viên khoá 2024 đăng ký học phần học kỳ II trước 23h59 ngày 05/12.

The target has one line per event. A field quotes its sentence verbatim and cites it::

    ACTION:đăng ký học phần học kỳ II@S1|TIME[DEADLINE]:trước 23h59 ngày 05/12@S1

The first field is the ACTION; TIME fields carry their role in brackets; the other
labels have no role. An empty target means the window has no event. ViT5 does not
generate normalized dates; the shared scorer normalizes predicted TIME spans.

Post-processing turns accepted fields into the draft schema of ``labeling.llm`` and
resolves offsets with ``parse_proposal``. A quote is accepted when it occurs exactly once
in its cited sentence under ``find_quote``; a quote that is absent or repeated is
rejected and counted as unsupported content. Offsets are half-open Python code point
positions in ``Notice.text``.
"""

import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields

from smartnotice.labeling.llm import parse_proposal
from smartnotice.schemas import Annotation, Notice

SPAN_LABELS = ("ACTION", "TIME", "AUDIENCE", "CONDITION", "CHANNEL", "DOCUMENT")
TIME_ROLES = ("START", "DEADLINE", "EVENT_TIME")
EVENT_SEPARATOR = "\n"
FIELD_SEPARATOR = "|"
SENTENCE_MARK = "@"
# The ViT5 vocabulary lacks these characters; training adds them as tokens.
FORMAT_TOKENS = (SENTENCE_MARK, FIELD_SEPARATOR, EVENT_SEPARATOR)
UNKNOWN = "<unk>"
EMPTY_TARGET = ""
DATE_LINE = "ngày tham chiếu: "
UNKNOWN_DATE = "không rõ"

SpanKey = tuple[int, int, str]
LinkKey = tuple[SpanKey, SpanKey, str]

_LABELS = "|".join(SPAN_LABELS)
_FIELD = re.compile(
    rf"^\s*(?P<label>{_LABELS})\s*(?:\[\s*(?P<role>[A-Z_]+)\s*\])?\s*:(?P<quote>.*)"
    rf"{re.escape(SENTENCE_MARK)}\s*S\s*(?P<code>\d+)\s*$",
    re.DOTALL,
)
# A field separator splits a line only where the next field begins, so a quote may
# contain the separator character.
_NEXT_FIELD = re.compile(rf"{re.escape(FIELD_SEPARATOR)}(?=\s*(?:{_LABELS})\s*[\[:])")
_CONTROL = re.compile(r"</s>|<pad>")


@dataclass(frozen=True)
class Window:
    """Identify consecutive sentences ``[first, stop)`` of a notice."""

    first: int
    stop: int

    def edge_distance(self, index: int) -> int:
        """Return how many sentences separate sentence ``index`` from the nearer edge."""
        return min(index - self.first, self.stop - 1 - index)


@dataclass
class ParseStats:
    """Count generated events and fields and every reason one was not accepted.

    ``unsupported_quotes`` and ``ambiguous_quotes`` form the numerator of the
    unsupported-content rate; ``fields`` is its denominator.
    """

    windows: int = 0
    empty_windows: int = 0
    events: int = 0
    fields: int = 0
    malformed_fields: int = 0
    unsupported_quotes: int = 0
    ambiguous_quotes: int = 0
    events_without_action: int = 0
    events_outside_owner: int = 0
    merged_duplicate_events: int = 0
    conflicting_arguments: int = 0
    invalid_events: int = 0
    accepted_events: int = 0

    def add(self, other: "ParseStats") -> None:
        """Accumulate another counter in place."""
        for item in fields(self):
            setattr(self, item.name, getattr(self, item.name) + getattr(other, item.name))

    def as_dict(self) -> dict:
        """Return the counters and the unsupported-content rate as JSON values."""
        counts = {item.name: getattr(self, item.name) for item in fields(self)}
        rejected = self.unsupported_quotes + self.ambiguous_quotes
        counts["unsupported_content_rate"] = rejected / self.fields if self.fields else 0.0
        return counts


@dataclass
class Prediction:
    """Hold typed document-offset spans and directed ACTION-to-argument links."""

    spans: set[SpanKey] = field(default_factory=set)
    links: set[LinkKey] = field(default_factory=set)


@dataclass(frozen=True)
class ResolvedField:
    """One accepted field: label, TIME role or None, and document offsets."""

    label: str
    role: str | None
    start: int
    end: int


@dataclass(frozen=True)
class ResolvedEvent:
    """An event of one window: its ACTION and accepted arguments, in output order."""

    window: Window
    sentence: int
    action: ResolvedField
    arguments: tuple[ResolvedField, ...]


def _flat(text: str) -> str:
    return " ".join(text.split())


def build_source(notice: Notice, window: Window) -> str:
    """Return the model input: reference date line and coded window sentences.

    Whitespace runs inside a sentence are shown as single spaces because the tokenizer
    keeps neither newlines nor repeated spaces; quotes are matched with the same rule.
    """
    date = notice.reference_date.isoformat() if notice.reference_date else UNKNOWN_DATE
    lines = [DATE_LINE + date]
    for code, sentence in enumerate(notice.sentences[window.first : window.stop], 1):
        lines.append(f"{SENTENCE_MARK}S{code} {_flat(sentence.text)}")
    return EVENT_SEPARATOR.join(lines)


def build_windows(
    notice: Notice, count_tokens: Callable[[str], int], max_tokens: int, overlap: int = 1
) -> list[Window]:
    """Pack consecutive sentences into windows whose source fits ``max_tokens`` tokens.

    ``count_tokens`` measures ``build_source`` text without special tokens, so callers
    subtract the end-of-sequence token from the model limit. Windows end at sentence
    boundaries and consecutive windows share ``overlap`` sentences. A sentence whose
    source alone exceeds the budget forms its own window and is truncated later by the
    tokenizer. A notice without sentences has no windows.
    """
    if max_tokens < 1 or overlap < 0:
        raise ValueError("max_tokens must be positive and overlap non-negative")
    count = len(notice.sentences)
    windows: list[Window] = []
    first = 0
    while first < count:
        stop = first + 1
        while stop < count and count_tokens(build_source(notice, Window(first, stop + 1))) <= (
            max_tokens
        ):
            stop += 1
        windows.append(Window(first, stop))
        if stop == count:
            break
        first = max(stop - overlap, first + 1)
    return windows


def owners(windows: list[Window]) -> dict[int, Window]:
    """Map each sentence to the window in which it lies farthest from an edge.

    Predictions in an overlap are kept from that window; ties keep the earlier window.
    """
    result: dict[int, Window] = {}
    for window in windows:
        for index in range(window.first, window.stop):
            best = result.get(index)
            if best is None or window.edge_distance(index) > best.edge_distance(index):
                result[index] = window
    return result


def _literal(piece: str) -> str:
    parts = []
    for word in piece.split():
        # The tokenizer normalizes a horizontal ellipsis to three full stops.
        escaped = re.escape(word).replace(r"\.\.\.", r"(?:\.\.\.|…)")
        # Decoding puts a space after an added format token such as "@".
        for mark in (SENTENCE_MARK, FIELD_SEPARATOR):
            escaped = escaped.replace(re.escape(mark), rf"\s*{re.escape(mark)}\s*")
        parts.append(escaped)
    return r"\s+".join(parts)


def _pattern(quote: str) -> re.Pattern[str] | None:
    quote = re.sub(rf"\s*([{re.escape(SENTENCE_MARK + FIELD_SEPARATOR)}])\s*", r"\1", quote)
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
    """Return every, possibly overlapping, match of a generated quote in text.

    Whitespace runs in the quote match any whitespace run, and spaces next to ``@`` or
    ``|`` are optional, because the tokenizer keeps neither newlines nor repeated spaces
    and decoding adds a space after these added tokens. ``<unk>`` matches one or more
    non-space characters; ``...`` also matches ``…``. Matches are ordered by start.
    """
    pattern = _pattern(quote)
    if pattern is None:
        return []
    matches = []
    position = 0
    while (match := pattern.search(text, position)) is not None:
        if match.end() > match.start():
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
    """A window target and the reference evidence the format cannot express."""

    text: str
    unquotable_spans: int = 0


def _sentence_of(notice: Notice, window: Window, start: int, end: int) -> int | None:
    for index in range(window.first, window.stop):
        sentence = notice.sentences[index]
        if sentence.start <= start and end <= sentence.end:
            return index
    return None


def linearize(
    annotation: Annotation,
    notice: Notice,
    window: Window,
    surface: Callable[[str], str] | None = None,
) -> Target:
    """Serialize the events whose ACTION lies in the window as one line per event.

    An event keeps the arguments that lie in the window. ``surface`` maps a quote to the
    form the model can emit (a tokenizer encode/decode round trip, which turns unknown
    characters into ``<unk>``). A span is omitted and counted when its quote does not
    occur exactly once in its sentence, because the parser would reject it; an event
    whose ACTION is omitted is dropped. Spans outside every event cannot be expressed.
    """
    by_id = {span.span_id: span for span in annotation.spans}
    unquotable: set[str] = set()

    def render(span_id: str, name: str) -> str | None:
        span = by_id[span_id]
        index = _sentence_of(notice, window, span.start, span.end)
        if index is None:
            return None
        sentence = notice.sentences[index]
        quote = _flat(span.text)
        if surface is not None:
            quote = _flat(surface(quote))
        local = (span.start - sentence.start, span.end - sentence.start)
        if find_quote(sentence.text, quote) != [local]:
            unquotable.add(span_id)
            return None
        return f"{name}:{quote}{SENTENCE_MARK}S{index - window.first + 1}"

    lines = []
    events = [
        event
        for event in annotation.events
        if _sentence_of(notice, window, *_bounds(by_id[event.action_span_id])) is not None
    ]
    for event in sorted(events, key=lambda e: _bounds(by_id[e.action_span_id])):
        action = render(event.action_span_id, "ACTION")
        if action is None:
            continue
        parts = [action]
        for argument in sorted(
            event.arguments, key=lambda a: (*_bounds(by_id[a.span_id]), a.role or "")
        ):
            span = by_id[argument.span_id]
            name = f"TIME[{argument.role}]" if span.label == "TIME" else span.label
            rendered = render(argument.span_id, name)
            if rendered is not None:
                parts.append(rendered)
        lines.append(FIELD_SEPARATOR.join(parts))
    return Target(EVENT_SEPARATOR.join(lines), len(unquotable))


def _bounds(span) -> tuple[int, int]:
    return span.start, span.end


def _resolve_field(
    raw: str, notice: Notice, window: Window, stats: ParseStats
) -> ResolvedField | None:
    stats.fields += 1
    match = _FIELD.match(raw)
    if match is None:
        stats.malformed_fields += 1
        return None
    label, role, quote = match["label"], match["role"], match["quote"].strip()
    code = int(match["code"])
    if (label == "TIME") != (role is not None) or (role and role not in TIME_ROLES):
        stats.malformed_fields += 1
        return None
    if not quote or not 1 <= code <= window.stop - window.first:
        stats.malformed_fields += 1
        return None
    sentence = notice.sentences[window.first + code - 1]
    matches = find_quote(sentence.text, quote)
    if not matches:
        stats.unsupported_quotes += 1
        return None
    if len(matches) > 1:
        stats.ambiguous_quotes += 1
        return None
    start, end = matches[0]
    return ResolvedField(label, role, sentence.start + start, sentence.start + end)


def parse(output: str, notice: Notice, window: Window, stats: ParseStats) -> list[ResolvedEvent]:
    """Resolve one generated target into events with document offsets.

    ``output`` is decoded text that keeps ``<unk>``. A field is accepted only when it is
    well formed and its quote occurs exactly once in the cited sentence. An event whose
    first field is not an accepted ACTION is dropped with its arguments; an ACTION in a
    later position counts as malformed.
    """
    output = unicodedata.normalize("NFC", _CONTROL.sub(" ", output)).strip()
    stats.windows += 1
    if output == EMPTY_TARGET:
        stats.empty_windows += 1
        return []
    events = []
    for line in output.split(EVENT_SEPARATOR):
        if not line.strip():
            continue
        stats.events += 1
        raws = [raw for raw in _NEXT_FIELD.split(line) if raw.strip()]
        resolved = [_resolve_field(raw, notice, window, stats) for raw in raws]
        action = resolved[0] if resolved else None
        if action is None or action.label != "ACTION":
            stats.events_without_action += 1
            continue
        arguments = []
        for item in resolved[1:]:
            if item is None:
                continue
            if item.label == "ACTION":
                stats.malformed_fields += 1
                continue
            arguments.append(item)
        index = _sentence_of(notice, window, action.start, action.end)
        events.append(ResolvedEvent(window, index, action, tuple(arguments)))
    return events


def _draft(notice: Notice, events: list[ResolvedEvent]) -> str:
    """Write accepted events in the draft schema read by ``parse_proposal``."""
    span_ids: dict[tuple[int, int, str], str] = {}
    spans, drafts = [], []

    def span_id(item: ResolvedField) -> str:
        key = (item.start, item.end, item.label)
        if key not in span_ids:
            span_ids[key] = f"p{len(span_ids) + 1}"
            sentence = next(
                s for s in notice.sentences if s.start <= item.start and item.end <= s.end
            )
            text = notice.text[item.start : item.end]
            exact, position = [], 0
            while (found := sentence.text.find(text, position)) != -1:
                exact.append(found)
                position = found + 1
            spans.append(
                {
                    "span_id": span_ids[key],
                    "label": item.label,
                    "sentence_id": sentence.sentence_id,
                    "text": text,
                    "occurrence": exact.index(item.start - sentence.start),
                }
            )
        return span_ids[key]

    for number, event in enumerate(events, 1):
        drafts.append(
            {
                "event_id": f"e{number}",
                "action_span_id": span_id(event.action),
                "arguments": [
                    {"span_id": span_id(item), "role": item.role} for item in event.arguments
                ],
            }
        )
    return json.dumps({"spans": spans, "events": drafts}, ensure_ascii=False)


def _merge_duplicates(events: list[ResolvedEvent], stats: ParseStats) -> list[ResolvedEvent]:
    """Join events of one ACTION and keep one role for each argument span."""
    merged: dict[tuple[int, int], list] = {}
    for event in events:
        key = (event.action.start, event.action.end)
        if key in merged:
            stats.merged_duplicate_events += 1
            merged[key][1].extend(event.arguments)
        else:
            merged[key] = [event, list(event.arguments)]
    result = []
    for event, arguments in merged.values():
        kept: dict[tuple[int, int, str], ResolvedField] = {}
        for item in arguments:
            key = (item.start, item.end, item.label)
            if key in kept:
                stats.conflicting_arguments += kept[key].role != item.role
                continue
            kept[key] = item
        result.append(ResolvedEvent(event.window, event.sentence, event.action, (*kept.values(),)))
    return result


def resolve_document(
    notice: Notice, windows: list[Window], events: Iterable[ResolvedEvent], stats: ParseStats
) -> Annotation:
    """Combine window events of one notice into a validated model annotation.

    An event is kept only from the window that owns its ACTION sentence (``owners``).
    Events are then checked with ``parse_proposal``; an event that fails validation is
    dropped and counted, and the remaining events are returned as one annotation.
    """
    owner = owners(windows)
    kept = []
    for event in events:
        if owner.get(event.sentence) != event.window:
            stats.events_outside_owner += 1
            continue
        kept.append(event)
    kept = _merge_duplicates(kept, stats)
    try:
        annotation = parse_proposal(notice, _draft(notice, kept))
    except ValueError:
        accepted: list[ResolvedEvent] = []
        for event in kept:
            try:
                parse_proposal(notice, _draft(notice, [*accepted, event]))
            except ValueError:
                stats.invalid_events += 1
                continue
            accepted.append(event)
        kept = accepted
        annotation = parse_proposal(notice, _draft(notice, kept))
    stats.accepted_events += len(kept)
    return annotation


def scorer_row(doc_id: str, prediction: Prediction) -> dict:
    """Return the prediction row read by the action-conditioned extraction scorer.

    ``stage_one_spans`` equals ``spans`` because ViT5 has no separate span stage.
    """
    spans = sorted([list(span) for span in prediction.spans])
    links = sorted([[list(a), list(b), role] for a, b, role in prediction.links])
    return {"doc_id": doc_id, "spans": spans, "stage_one_spans": spans, "links": links}
