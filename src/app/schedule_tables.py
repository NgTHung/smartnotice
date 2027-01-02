"""Read registration schedules that a notice states as table rows.

HCMUS pages mark table headers with bold cells instead of `th`, so `parse_html` prints
a header line and data lines whose cells all start with `Cột N: `. Fixed rules read the
rows of such a table, because its dates have a meaning only together with the header.
"""

import re
from dataclasses import dataclass
from itertools import pairwise

from smartnotice.preprocessing.dates import normalize_time_evidence
from smartnotice.schemas import Annotation, Argument, Event, Notice, Span, SpanLabel

type _Range = tuple[int, int]

_CELL = re.compile(r"(?:^|; )Cột (\d+):")
# `parse_html` can put a space inside a word that spans two inline tags, so headers are
# compared without spaces.
_COLUMNS = {
    "START": re.compile(r"từ(?:\d{1,2}(?:h|g|giờ)(?:\d{2})?)?(?:ngày)?"),
    "DEADLINE": re.compile(r"đến(?:\d{1,2}(?:h|g|giờ)(?:\d{2})?)?(?:ngày)?"),
    "ACTION": re.compile(r"nộidung(?:thựchiện)?"),
    "AUDIENCE": re.compile(r"(?:khóa|khoá|khoa|ngành|đốitượng|sinhviên).*"),
}
_EVERYONE = re.compile(
    r"tất cả(?: (?:các|cá))?(?: (?:khóa|khoá|khoa|ngành|sinh viên))?", re.IGNORECASE
)
_COHORT = re.compile(r"\b(?:(?:k|khóa|khoá)\s*(?:20)?|20)(\d{2})\b")


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """Locate one data row by half-open character offsets into the prepared text.

    `audience` holds the cells that restrict the students. A cell such as `Tất cả`
    restricts nobody and appears only in `everyone`.
    """

    header: _Range
    line: _Range
    action: _Range
    start: _Range
    deadline: _Range
    audience: tuple[_Range, ...]
    everyone: tuple[_Range, ...]


def _cells(line: str, offset: int) -> list[_Range]:
    """Return the trimmed cell ranges, or nothing unless columns count up from 1."""
    labels = list(_CELL.finditer(line))
    if [int(label[1]) for label in labels] != list(range(1, len(labels) + 1)):
        return []
    edges = [label.start() for label in labels] + [len(line)]
    cells = []
    for label, (_, end) in zip(labels, pairwise(edges), strict=True):
        value = line[label.end() : end]
        start = offset + label.end() + len(value) - len(value.lstrip())
        cells.append((start, start + len(value.strip())))
    return cells


def _roles(headers: list[str]) -> list[str | None] | None:
    """Name the role of each column, or return None for another kind of table."""
    folded = [re.sub(r"\s+", "", header).casefold() for header in headers]
    roles = [
        next((role for role, form in _COLUMNS.items() if form.fullmatch(header)), None)
        for header in folded
    ]
    known = all(roles.count(role) == 1 for role in ("START", "DEADLINE", "ACTION"))
    return roles if known else None


def read_schedule_rows(text: str) -> list[ScheduleRow]:
    """Return the rows of tables with `Từ`, `Đến` and `Nội dung` columns, in page order.

    Skip a row whose number of cells differs from the header, because a merged cell
    shifts its columns, and a row with an empty date or action. The caller checks that
    the date cells hold dates.
    """
    rows = []
    header = roles = None
    offset = 0
    for line in text.split("\n"):
        cells = _cells(line, offset)
        where = offset, offset + len(line)
        offset += len(line) + 1
        if not cells:
            header = roles = None
            continue
        if found := _roles([text[start:end] for start, end in cells]):
            header, roles = where, found
            continue
        if header is None or roles is None or len(cells) != len(roles):
            continue
        by_role: dict[str | None, list[_Range]] = {}
        for role, (start, end) in zip(roles, cells, strict=True):
            if start < end:
                by_role.setdefault(role, []).append((start, end))
        if not {"START", "DEADLINE", "ACTION"} <= by_role.keys():
            continue
        audience = by_role.get("AUDIENCE", [])
        everyone = [cell for cell in audience if _EVERYONE.fullmatch(text[slice(*cell)])]
        rows.append(
            ScheduleRow(
                header=header,
                line=where,
                action=by_role["ACTION"][0],
                start=by_role["START"][0],
                deadline=by_role["DEADLINE"][0],
                audience=tuple(cell for cell in audience if cell not in everyone),
                everyone=tuple(everyone),
            )
        )
    return rows


def audience_key(text: str, row: ScheduleRow) -> str:
    """Return the restricted audience of a row, equal for spellings of one cohort.

    `K25`, `K2025`, `Khóa 2025` and `2025` agree. Return an empty string for a row
    that addresses everyone.
    """
    cells = (" ".join(text[start:end].casefold().split()) for start, end in row.audience)
    return "; ".join(_COHORT.sub(r"k\1", cell) for cell in cells)


def _overlap(a: _Range, b: _Range) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _dates(notice: Notice, row: ScheduleRow) -> list[Argument] | None:
    """Return START and DEADLINE without span IDs, or None when the row is unreadable."""
    found = []
    for role, (start, end) in (("START", row.start), ("DEADLINE", row.deadline)):
        day, inferred = normalize_time_evidence(notice.text[start:end], notice.reference_date)
        found.append(Argument(span_id="", role=role, normalized_date=day, inferred=inferred))
    first, last = (argument.normalized_date for argument in found)
    if (first is None and last is None) or (first and last and first > last):
        return None
    return found


def apply_schedule_tables(notice: Notice, annotation: Annotation) -> Annotation:
    """Replace the events that a model found inside schedule rows by one event per row.

    The row supplies the action, dates and restricted audience, and the header line joins
    the evidence. An event that the model found in the row keeps its other details, and
    an audience from the prose applies to every row of the table. Rows without a readable
    date, or with a deadline before the start, keep the model's events, as does a row
    with a cell that crosses a sentence boundary.
    """
    rows = []
    for row in read_schedule_rows(notice.text):
        cells = [row.action, row.start, row.deadline, *row.audience]
        dates = _dates(notice, row)
        if dates and all(
            any(s.start <= start and end <= s.end for s in notice.sentences) for start, end in cells
        ):
            rows.append((row, dates))
    if not rows:
        return annotation

    spans = {span.span_id: span for span in annotation.spans}

    def add(cell: _Range, label: SpanLabel) -> str:
        # Cells never overlap, so the offset identifies one. Model spans use `s` IDs.
        start, end = cell
        span_id = f"t{start}"
        spans[span_id] = Span(
            span_id=span_id, label=label, start=start, end=end, text=notice.text[start:end]
        )
        return span_id

    def where(span_id: str) -> _Range:
        return spans[span_id].start, spans[span_id].end

    def within(event: Event, row: ScheduleRow) -> bool:
        return _overlap(where(event.action_span_id), row.line)

    replaced = [e for e in annotation.events if any(within(e, row) for row, _ in rows)]
    table = [area for row, _ in rows for area in (row.header, row.line)]
    events = [event for event in annotation.events if event not in replaced]
    for row, dates in rows:
        action = add(row.action, "ACTION")
        arguments = [
            argument.model_copy(update={"span_id": add(cell, "TIME")})
            for argument, cell in zip(dates, (row.start, row.deadline), strict=True)
        ]
        arguments += [Argument(span_id=add(cell, "AUDIENCE")) for cell in row.audience]
        read = [row.action, row.start, row.deadline, *row.audience, *row.everyone]
        kept: dict[str, None] = {}
        for event in replaced:
            own = within(event, row)
            shared = own or any(within(event, r) for r, _ in rows if r.header == row.header)
            for argument in event.arguments:
                label, place = spans[argument.span_id].label, where(argument.span_id)
                outside = not any(_overlap(place, area) for area in table)
                beside = _overlap(place, row.line) and not any(_overlap(place, c) for c in read)
                if label == "TIME":
                    continue
                if (own and (outside or beside)) or (shared and outside and label == "AUDIENCE"):
                    kept[argument.span_id] = None
        arguments += [Argument(span_id=span_id) for span_id in kept]
        linked = [row.header, *(where(i) for i in (action, *(a.span_id for a in arguments)))]
        events.append(
            Event(
                event_id="",
                action_span_id=action,
                arguments=arguments,
                evidence_sentence_ids=[
                    s.sentence_id
                    for s in notice.sentences
                    if any(_overlap((s.start, s.end), place) for place in linked)
                ],
            )
        )
    events.sort(key=lambda event: where(event.action_span_id))
    used = {i for e in events for i in (e.action_span_id, *(a.span_id for a in e.arguments))}
    return annotation.model_copy(
        update={
            "spans": [span for span_id, span in spans.items() if span_id in used],
            "events": [
                event.model_copy(update={"event_id": f"e{index}"})
                for index, event in enumerate(events)
            ],
        }
    )
