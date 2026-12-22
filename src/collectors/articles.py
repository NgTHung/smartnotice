"""Extract one public notice from an article page, or reject it with a reason code."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup, Tag
from smartnotice.parsers.html import parse_html

if TYPE_CHECKING:
    from .sources import Source

# Text extraction time grows with the number of tags. Embedded images do not count.
MAX_TAGS = 5000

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
    r"kết quả|chúc mừng|thư mời|dssv|(?<!được công bố )danh sách"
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
_DATED = re.compile(
    r"(?:trước|chậm nhất|hạn(?: cuối| chót)?|từ|đến)[^.!?\n]{0,30}\b\d{1,2}[/.-]\d{1,2}"
)
_DISPLAYED = re.compile(r"(?:\w+, )?(\d{2}/\d{2}/\d{4})(?: - \d{2}:\d{2})?")
_STUDENT_ID_HEADER = re.compile(r"\b(?:mssv|mshv|mã\s*(?:số\s*)?(?:sv|hv|sinh viên|học viên))\b")
_NAME_HEADER = re.compile(r"\bhọ(?: và)? tên\b")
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


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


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
    if not shown:
        return listed, "unverified" if listed else "missing"
    candidate = displayed_date(shown)
    if candidate is None:
        return None, "invalid"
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
    # Long cells are instructions, which may mention the same field names and numbers.
    cells = [_fold(cell.get_text(" ", strip=True)) for cell in table.select("th, td")]
    cells = [cell for cell in cells if len(cell) <= 60]
    if any(_STUDENT_ID_HEADER.search(cell) for cell in cells):
        return sum(bool(_IDENTIFIER.search(cell)) for cell in cells) >= 2
    if any(_NAME_HEADER.search(cell) for cell in cells) and any("ngày sinh" in c for c in cells):
        return sum(displayed_date(cell) is not None for cell in cells) >= 2
    return False


def _own_prose(body: Tag) -> str:
    """Return folded body text without links, media or hidden content."""
    # Browsers show any whitespace run as one space; only block tags break lines.
    copy = BeautifulSoup(re.sub(r"\s+", " ", str(body)), "html.parser")
    for tag in copy.select("a, img, iframe, object, embed"):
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
    segments = re.split(r"\n+|(?<=[.!?;])\s+", prose)
    if not any(
        _ACTION.search(segment) and (not _HANDOFF.search(segment) or _DATED.search(segment))
        for segment in segments
    ):
        raise NoticeRejected("no_action_prose")

    text = parse_html(raw, source.body_selector)
    candidate, status = _publication_date(soup, source.date_selector, listed_date)
    warnings = {
        "attachment_context_review": _HANDOFF.search(prose),
        "replacement_character": "\ufffd" in text,
        "merged_table_cells": bodies[0].select_one(
            "td[rowspan], td[colspan], th[rowspan], th[colspan]"
        ),
    }
    return Article(
        title, text, candidate, status, tuple(name for name, found in warnings.items() if found)
    )
