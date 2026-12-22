"""Extract one public notice from an article page, or reject it with a reason code."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag
from smartnotice.parsers.html import parse_html

if TYPE_CHECKING:
    from .sources import Source

# Text extraction time grows with the number of tags. Embedded images do not count.
MAX_TAGS = 5000
FILE_PATH = re.compile(r"\.(?:pdf|jpe?g|png|gif|webp|zip|rar|docx?|xlsx?|pptx?)$", re.I)

_TOPICS = (
    "học phần",
    "học phí",
    "học bổng",
    "tốt nghiệp",
    "học tập",
    "học vụ",
    "bảo lưu",
    "chuyển ngành",
    "nhập học",
    "ngành học",
    "sinh hoạt công dân",
    "rèn luyện",
    "chứng chỉ",
    "văn bằng",
    "miễn giảm",
    "xác nhận",
    "bảo hiểm",
    "thực tập",
    "học lại",
    "thi lại",
    "phúc khảo",
    "thời khóa biểu",
    "nghỉ học",
    "giáo dục quốc phòng",
    "anh văn",
    "ngoại ngữ",
    "nộp đơn",
    "nộp hồ sơ",
    "hoàn tất chương trình",
    "đánh giá môn học",
    "căn cước",
)
# "Được công bố danh sách" describes the audience of a notice, not a published list.
_EXCLUDED = re.compile(
    r"(?:^|\b(?:thông báo|tb|công bố|tra cứu|về|việc|v/v)|[\]):_–-]) ?kết quả"
    r"|chúc mừng|thư mời|dssv|(?<!được công bố )danh sách"
    r"|^(?:thông báo )?lễ trao"
    r"|^(?:ban hành )?(?:quy chế|quy định)|^quyết định|^cảnh báo|^thông tin giải đáp"
)
_ACTIONS = (
    "đăng ký",
    "nộp",
    "hoàn thành",
    "điều chỉnh",
    "bổ sung",
    "xác nhận",
    "cập nhật thông tin",
    "thực hiện",
    "đề nghị",
    "khảo sát",
    "tham gia",
    "đóng học phí",
    "đóng phí",
    "thanh toán",
    "kiểm tra",
    "phản hồi",
    "khiếu nại",
    "tham dự",
    "nghỉ học",
    "tiếp nhận",
)
_ACTION = re.compile(r"(?<!\w)(?:" + "|".join(_ACTIONS) + r")(?!\w)")
_HANDOFF = re.compile(
    r"(?:file|tệp|tập tin|tài liệu) đính kèm|(?:file|link) sau|xem chi tiết tài liệu|trong 2 file"
)
# A period after these abbreviations does not end a sentence.
_SEGMENT_END = re.compile(
    r"\n+|(?<=[.!?;])(?<!\bp\.)(?<!\btp\.)(?<!\bq\.)(?<!\bts\.)(?<!\bgs\.)(?<!\bths\.)(?<!\bpgs\.)\s+"
)
_DATED = re.compile(
    r"(?:trước|chậm nhất|hạn(?: cuối| chót)?|từ|đến)[^.!?\n]{0,30}\b\d{1,2}[/.-]\d{1,2}"
)
_DISPLAYED = re.compile(r"(?:\w+, )?(\d{2}/\d{2}/\d{4})(?: - \d{2}:\d{2})?")
# These labels never match inside a class or department name, which would hide a roster.
_OTHER_NUMBER = re.compile(
    r"\b(?:tài khoản|stk|điện thoại|sđt|hotline|liên hệ|gọi|zalo|zoom|số tiền|học phí|ví dụ)\b"
)
_STUDENT_ID_HEADER = re.compile(
    r"\b(?:mssv|msv|mshv|mã\s*(?:số\s*)?(?:sv|hv|sinh viên|học viên))\b"
)
_NAME_HEADER = re.compile(r"\bhọ(?: và)? tên\b|\btên (?:sv|sinh viên|học viên)\b")
_FAMILY_NAME = re.compile(r"họ(?: (?:và )?(?:chữ |tên )?(?:đệm|lót))?")
_BIRTH_HEADER = re.compile(r"\b(?:ngày|năm) sinh\b")
# Years outside 1940-2019 belong to deadlines rather than students.
_BIRTHDATE = re.compile(
    r"(?<!\d)\d{1,2}([/.-])\d{1,2}\1(?:19\d\d|20[01]\d|[4-9]\d|[01]\d)(?!\d)"
    r"|(?<!\d)(?:19\d\d|20[01]\d)-\d{1,2}-\d{1,2}(?!\d)"
)
_LATE_TONE = re.compile(r"(o(?=[àáảãạèéẻẽẹ])|(?<!q)u(?=[ỳýỷỹỵ]))(\w)(?!\w)")
_IDENTIFIER = re.compile(r"(?<!\w)(?:\d{6,12}|\d{3,10}x{2,6})(?!\w)")


class NoticeRejected(ValueError):
    """Reject a downloaded page with a stable reason code that quotes no page text."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Article:
    """Carry extracted text and an unverified publication date.

    date_status is unverified, missing, invalid or conflict. No status permits using
    date_candidate as a reference date before someone verifies it.
    """

    title: str
    text: str
    date_candidate: date | None
    date_status: str
    warnings: tuple[str, ...]


def _move_tone(match: re.Match[str]) -> str:
    vowel, tone = unicodedata.normalize("NFD", match[2])
    return unicodedata.normalize("NFC", match[1] + tone + vowel)


def _fold(text: str) -> str:
    """Normalize case, spaces and tone placement, so that khoá matches khóa."""
    text = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    return _LATE_TONE.sub(_move_tone, text)


def title_reason(title: str) -> str:
    """Return eligible, excluded_title or outside_academic_scope for a title.

    This keyword rule limits requests to likely student tasks. It is neither an
    annotation nor a judgment of the notice content.
    """
    title = _fold(title)
    if _EXCLUDED.search(title):
        return "excluded_title"
    if not any(topic in title for topic in _TOPICS):
        return "outside_academic_scope"
    return "eligible"


def displayed_date(text: str) -> date | None:
    """Read DD/MM/YYYY with an optional weekday and time, or return None."""
    match = _DISPLAYED.fullmatch(text.strip())
    try:
        return datetime.strptime(match[1], "%d/%m/%Y").date() if match else None
    except ValueError:
        return None


def _publication_date(
    soup: BeautifulSoup, selector: str | None, listed: date | None
) -> tuple[date | None, str]:
    nodes = soup.select(selector) if selector else []
    metadata = soup.select('meta[property="article:published_time"]')
    if len(nodes) > 1 or len(metadata) > 1:
        return None, "conflict"
    shown = nodes[0].get_text(" ", strip=True) if nodes else ""
    candidate = displayed_date(shown) if shown else listed
    if candidate is None:
        return None, "invalid" if shown else "missing"
    if metadata:
        try:
            published = datetime.fromisoformat(metadata[0].get("content", ""))
            if published.tzinfo is not None:
                published = published.astimezone(timezone(timedelta(hours=7)))
        except (ValueError, OverflowError):
            return candidate, "invalid"
        if published.date() != candidate:
            return candidate, "conflict"
    return candidate, "unverified"


def _is_roster(table: Tag) -> bool:
    """Report student IDs or birthdates in short cells, unless a label names other numbers."""
    rows: dict[int, list[str]] = {}
    for cell in table.select("th, td"):
        text = _fold(cell.get_text(" ", strip=True))
        # Long cells are instructions, which may mention the same field names and numbers.
        rows.setdefault(id(cell.parent), []).append(text if len(text) <= 60 else "")
    cells = [cell for row in rows.values() for cell in row]
    split_name = "tên" in cells and any(_FAMILY_NAME.fullmatch(cell) for cell in cells)
    named = split_name or any(_NAME_HEADER.search(cell) for cell in cells)
    needed = 1 if named else 2
    if any(_BIRTH_HEADER.search(cell) for cell in cells):
        if sum(bool(_BIRTHDATE.search(cell)) for cell in cells) >= needed:
            return True
    if not any(_STUDENT_ID_HEADER.search(cell) for cell in cells):
        return False
    found, headers = 0, {}
    for row in rows.values():
        # The last row without numbers heads the rows below it. Merged cells shift
        # columns, so a header applies only to rows of the same length.
        if not any(map(_IDENTIFIER.search, row)):
            headers[len(row)] = row
        header = headers.get(len(row), [""] * len(row))
        for index, cell in enumerate(row):
            labels = (cell, row[index - 1] if index else "", header[index])
            if _IDENTIFIER.search(cell) and not any(map(_OTHER_NUMBER.search, labels)):
                found += 1
    return found >= needed


def _links_file(body: Tag) -> bool:
    for anchor in body.select("a[href]"):
        try:
            if FILE_PATH.search(urlsplit(anchor["href"].strip()).path):
                return True
        except ValueError:  # A malformed address identifies no file.
            continue
    return False


def _own_prose(body: Tag) -> str:
    """Return folded body text without links, media or hidden content."""
    # Browsers show any whitespace run as one space; only block tags break lines.
    copy = BeautifulSoup(re.sub(r"\s+", " ", str(body)), "html.parser")
    for tag in copy.select("a[href], img, iframe, object, embed"):
        tag.decompose()
    return unicodedata.normalize("NFC", parse_html(str(copy))).casefold()


def parse_article(raw: bytes, source: Source, *, listed_date: date | None = None) -> Article:
    """Extract the single title and body that a source configures.

    Raise NoticeRejected for a changed layout, a title outside the sampling scope,
    a table of students, a body above MAX_TAGS, or a page whose instructions exist
    only in links and attachments. listed_date serves as the candidate when the
    article shows none. Merged table cells, attachment references and replacement
    characters add a warning. The text still needs normalization, redaction and
    human privacy review.
    """
    soup = BeautifulSoup(raw, "html.parser")
    bodies, titles = soup.select(source.body_selector), soup.select(source.title_selector)
    if len(bodies) != 1:
        raise NoticeRejected("body_selector_mismatch")
    title = unicodedata.normalize("NFC", titles[0].get_text(" ", strip=True)) if titles else ""
    if len(titles) != 1 or not title:
        raise NoticeRejected("title_selector_mismatch")
    reason = title_reason(title)
    if reason != "eligible":
        raise NoticeRejected(reason)
    if len(bodies[0].find_all(True, limit=MAX_TAGS + 1)) > MAX_TAGS:
        raise NoticeRejected("oversized_body")
    if any(_is_roster(table) for table in bodies[0].select("table")):
        raise NoticeRejected("personal_roster")

    prose = _own_prose(bodies[0])
    if "nhiệm vụ của các đơn vị" in prose:
        raise NoticeRejected("staff_administration")
    segments = _SEGMENT_END.split(prose)
    if not any(
        _ACTION.search(segment) and (not _HANDOFF.search(segment) or _DATED.search(segment))
        for segment in segments
    ):
        raise NoticeRejected("no_action_prose")

    text = parse_html(raw, source.body_selector)
    candidate, status = _publication_date(soup, source.date_selector, listed_date)
    warnings = {
        "attachment_context_review": _HANDOFF.search(_fold(text)) or _links_file(bodies[0]),
        "replacement_character": "\ufffd" in text,
        "merged_table_cells": bodies[0].select_one(
            "td[rowspan], td[colspan], th[rowspan], th[colspan]"
        ),
    }
    return Article(
        title, text, candidate, status, tuple(name for name, found in warnings.items() if found)
    )
