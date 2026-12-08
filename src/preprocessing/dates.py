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


_DATE_WITH_CUE = re.compile(
    r"\s*(?:(?:trước|chậm nhất|hạn chót|đến(?: hết)?|từ)\s*:?\s*)?"
    r"(?:ngày\s+)?(\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{4})?)\s*",
    re.IGNORECASE,
)


def normalize_time_evidence(
    value: str, reference_date: date | None = None
) -> tuple[date | None, bool]:
    """Normalize a single numeric date with an optional cue while preserving source evidence.

    Missing years follow the reference-date policy of normalize_date. Durations, intervals,
    relative expressions, and text with multiple dates remain unresolved.
    """
    match = _DATE_WITH_CUE.fullmatch(value)
    if not match:
        return None, False
    return normalize_date(match[1].replace(".", "/"), reference_date)
