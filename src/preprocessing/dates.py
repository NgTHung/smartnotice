"""Normalize explicit numeric dates without guessing relative expressions."""

import re
from datetime import date


def normalize_date(value: str, reference_date: date | None = None) -> tuple[date | None, bool]:
    """Return (date, inferred-year flag), or (None, False) when unresolved.

    Missing years use the reference year without rollover assumptions. Relative
    dates remain unresolved so annotation review controls their interpretation.
    """
    match = re.fullmatch(r"\s*(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}))?\s*", value)
    if not match:
        return None, False
    day, month, year = match.groups()
    if year is None and reference_date is None:
        return None, False
    try:
        return date(int(year) if year else reference_date.year, int(month), int(day)), year is None
    except ValueError:
        return None, False


# A date never starts or ends inside a longer number, a range such as `10-12/11/2026`,
# a month such as `11/2026` or a clock range such as `9h00-11h00`.
_DATE = re.compile(
    r"(?<![\dhg:/.-])(\d{1,2})(?:[/.-](\d{1,2})(?:[/.-](\d{4}))?(?![/.-]?\d|\s*(?:h|g|:))"
    r"|\s+tháng\s+(\d{1,2})(?:\s+năm\s+(\d{4}))?(?!\d))",
    re.IGNORECASE,
)
_CLOCK_OR_WEEKDAY = (
    r"(?<!\d)\d{1,2}\s*(?:(?:giờ|h|g)(?:\s*\d{2}(?!\d))?(?:\s*(?:phút|ph|p)\b)?|:\s*\d{2}(?!\d))"
    r"|\bthứ\s*(?:[2-7]|hai|ba|tư|năm|sáu|bảy|bẩy)\b|\bchủ\s+nhật\b|\bCN\b"
    r"|\b(?:buổi\s+)?(?:sáng|trưa|chiều|tối)\b"
)
_BEFORE_DATE = re.compile(
    _CLOCK_OR_WEEKDAY
    + r"|\b(?:trước|chậm\s+nhất|hạn\s+chót|hạn\s+cuối|đến|tới|hết|(?:kể\s+)?từ|nay|vào|lúc|là"
    r"|dự\s+kiến|ngày|mai|hôm\s+nay|tuần\s+(?:này|sau|tới))\b",
    re.IGNORECASE,
)
_AFTER_DATE = re.compile(_CLOCK_OR_WEEKDAY + r"|\b(?:từ|đến|lúc|dự\s+kiến)\b", re.IGNORECASE)
_PUNCTUATION = re.compile(r"[\s,;:.|()–—-]*")
_COLUMN_PREFIX = re.compile(r"^\s*[;|]?\s*(?:cột\s+[1-9]\d?:\s*|[1-9]\d?:\s+(?=\d))", re.I)
_COLUMN_SUFFIX = re.compile(r"[;|]\s*(?:cột(?:\s+[1-9]\d?)?\s*:?|[1-9]\d?:)\s*$", re.I)
_SHORT_YEAR = re.compile(r"(?<![\d/.-])(\d{1,2}/\d{1,2}/)([0-4]\d)(?!\d)")


def normalize_time_evidence(
    value: str, reference_date: date | None = None
) -> tuple[date | None, bool]:
    """Normalize the single date of a time expression while preserving source evidence.

    A cue such as `trước`, a clock time or range, a weekday, a part of the day and
    Markdown emphasis can surround the date. Ignore bordering column markers.
    Slash dates with years 00–49 denote 2000–2049 without borrowing the reference
    year. Other two-digit years stay unresolved. Missing years follow the reference-date
    policy of normalize_date. Durations, intervals, relative expressions, text with
    several dates and any other wording remain unresolved.
    """
    value = value.replace("*", "")
    value = _COLUMN_SUFFIX.sub("", _COLUMN_PREFIX.sub("", value))
    value = _SHORT_YEAR.sub(r"\g<1>20\2", value)
    dates = list(_DATE.finditer(value))
    if len(dates) != 1:
        return None, False
    (match,) = dates
    for pattern, rest in (
        (_BEFORE_DATE, value[: match.start()]),
        (_AFTER_DATE, value[match.end() :]),
    ):
        if not _PUNCTUATION.fullmatch(pattern.sub(" ", rest)):
            return None, False
    day, month, year, named_month, named_year = match.groups()
    year = year or named_year
    parts = [day, month or named_month, *([year] if year else [])]
    return normalize_date("/".join(parts), reference_date)
