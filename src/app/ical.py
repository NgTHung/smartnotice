"""Write iCalendar text for one task or for a saved workspace subscription."""

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from .contracts import Task

# Prefixes keep several dates of one task apart in a calendar view.
PREFIXES = {"due": "Hạn: ", "start": "Bắt đầu: ", "event_date": ""}


def _text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Fold a content line at 75 UTF-8 octets without splitting a code point."""
    parts, current, size = [], "", 0
    for character in line:
        width = len(character.encode())
        if size + width > 75:
            parts.append(current)
            current, size = " ", 1
        current += character
        size += width
    parts.append(current)
    return "\r\n".join(parts)


def subscribed(tasks: Iterable[Task]) -> list[Task]:
    """Keep tasks that apply to the profile and that the user has not cancelled."""
    return [t for t in tasks if t.decision.label == "APPLIES" and t.status != "cancelled"]


def has_dates(task: Task) -> bool:
    """Report whether the task has at least one date to export."""
    return any(getattr(task, name) for name in PREFIXES)


def calendar(tasks: Iterable[Task], *, now: datetime | None = None) -> str:
    """Return CRLF iCalendar text with one all-day VEVENT per known task date.

    Each UID combines the event ID and date field, and SEQUENCE follows the task
    version, so a subscribed calendar replaces the entry after a reschedule. A
    source cancellation exports `STATUS:CANCELLED`. A postponed task without dates
    exports no VEVENT, which removes it from subscribed calendars. Only the action
    name, dates and status leave the tracker; evidence text and the profile do not.
    """
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SmartNotice//Tracker//VI",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:SmartNotice",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    for task in tasks:
        cancelled = task.source_status == "cancelled"
        status = "CANCELLED" if cancelled else "CONFIRMED"
        if not cancelled and (
            task.source_status in {"unknown", "postponed"}
            or task.status_review
            or task.extraction_review
        ):
            status = "TENTATIVE"
        marker = "[Hủy] " if cancelled else "[Xong] " if task.status == "done" else ""
        for name, prefix in PREFIXES.items():
            day = getattr(task, name)
            if day is None:
                continue
            lines += [
                "BEGIN:VEVENT",
                f"UID:{task.id}-{name}@smartnotice.invalid",
                f"SEQUENCE:{task.version}",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
                # Without DTEND, an all-day event lasts one day.
                *([f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"] if day < date.max else []),
                "SUMMARY:" + _text(marker + prefix + task.action),
                "STATUS:" + status,
                "TRANSP:TRANSPARENT",
                "END:VEVENT",
            ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
