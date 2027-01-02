import unicodedata
from datetime import date
from email.message import EmailMessage

import pytest
from smartnotice.parsers.email import parse_email
from smartnotice.parsers.html import parse_html
from smartnotice.preprocessing.dates import normalize_date, normalize_time_evidence
from smartnotice.preprocessing.text import normalize_and_redact, segment_sentences


def test_email_mime_prefers_plain_and_removes_history():
    message = EmailMessage()
    message["Date"] = "Tue, 20 Oct 2026 09:00:00 +0700"
    message["From"] = "Private Sender <sender@example.invalid>"
    message["References"] = "<root@example.invalid> <reply@example.invalid>"
    message.set_content("Nộp hồ sơ ngày 30/10.\n> Bản cũ\n-- \nChữ ký riêng")
    message.add_alternative("<p>HTML alternative</p>", subtype="html")
    message.add_attachment(b"attachment text", maintype="application", subtype="octet-stream")
    text, reference, thread = parse_email(message.as_bytes())
    assert "Nộp hồ sơ" in text
    assert all(value not in text for value in ["Bản cũ", "Chữ ký", "Private", "alternative"])
    assert reference == date(2026, 10, 20)
    assert thread == "<root@example.invalid>"


def test_html_email_and_missing_date():
    message = EmailMessage()
    message.set_content("<p>Nộp hồ sơ</p>", subtype="html")
    text, reference, _ = parse_email(message.as_bytes())
    assert text == "Nộp hồ sơ"
    assert reference is None


def test_inline_html_preserves_phrases_and_block_boundaries():
    text = parse_html(
        "<article><p>Nộp <strong>hồ sơ</strong> trước hạn.</p><p>Nhận kết quả.</p></article>"
    )
    assert "Nộp hồ sơ trước hạn." in text
    normalized, _ = normalize_and_redact(text)
    assert len(segment_sentences(normalized)) == 2


def test_html_table_retains_date_roles_and_selected_body():
    text = parse_html(
        """<nav>MENU</nav><article><p>Nộp hồ sơ</p>
        <table><tr><th>Việc</th><th>Hạn chót</th></tr>
        <tr><td>Học bổng</td><td>30/10/2026</td></tr></table>
        <script>SECRET</script></article><aside>EXCLUDED</aside>""",
        "article",
    )
    assert "Việc: Học bổng; Hạn chót: 30/10/2026" in text
    assert all(value not in text for value in ["SECRET", "MENU", "EXCLUDED"])
    with pytest.raises(ValueError, match="selector"):
        parse_html("<p>Text</p>", ".absent")


def test_nfc_redaction_precedes_exact_sentence_offsets():
    original = "Nguyễn Văn Mẫu nộp ngày 30/10/2026.\nEmail: x@example.invalid; MSSV: 24000001."
    text, count = normalize_and_redact(unicodedata.normalize("NFD", original), ["Nguyễn Văn Mẫu"])
    assert count == 3
    assert text.startswith("[NAME]") and "[EMAIL]" in text and "[STUDENT_ID]" in text
    assert "30/10/2026" in text
    sentences = segment_sentences(text)
    assert len(sentences) == 2
    assert all(text[s.start : s.end] == s.text for s in sentences)


@pytest.mark.parametrize(
    ("value", "reference", "expected", "inferred"),
    [
        ("30/10/2026", None, date(2026, 10, 30), False),
        ("01/11", date(2026, 10, 20), date(2026, 11, 1), True),
        ("01/11", None, None, False),
        ("31/02/2026", None, None, False),
        ("thứ Sáu tuần này", date(2026, 10, 20), None, False),
    ],
)
def test_numeric_date_normalization(value, reference, expected, inferred):
    assert normalize_date(value, reference) == (expected, inferred)


def test_segmentation_keeps_titles_and_list_markers_with_their_text():
    text = (
        "1. Liên hệ PGS.TS. Mai tại TP. Hồ Chí Minh. Nộp đơn.\na. Đóng phí!\n*2. Họp ở phòng 1. Về."
    )
    sentences = segment_sentences(text)
    assert [s.text for s in sentences] == [
        "1. Liên hệ PGS.TS. Mai tại TP. Hồ Chí Minh.",
        "Nộp đơn.",
        "a. Đóng phí!",
        "*2. Họp ở phòng 1.",
        "Về.",
    ]
    assert all(text[s.start : s.end] == s.text for s in sentences)


def test_html_excludes_view_counter_inside_article():
    raw = (
        "<article><p>Sinh viên đăng ký trước 30/10.</p>"
        "<div class='post-views'><span>Views:</span><span>728</span></div></article>"
    )
    assert parse_html(raw, "article") == "Sinh viên đăng ký trước 30/10."


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("trước ngày 25/12/2026", (date(2026, 12, 25), False)),
        ("25.12.2026", (date(2026, 12, 25), False)),
        ("đến hết ngày 25/12", (date(2026, 12, 25), True)),
        ("trước 17h00 ngày 25/12/2026", (date(2026, 12, 25), False)),
        ("trước 11 giờ 30, ngày 25/12/2026.", (date(2026, 12, 25), False)),
        ("từ 15g00 ngày 25/12", (date(2026, 12, 25), True)),
        ("14h00-16h00, thứ sáu, ngày 25/12/2026", (date(2026, 12, 25), False)),
        ("13:30 – 16:30 | 25-12-2026", (date(2026, 12, 25), False)),
        ("ngày thứ Sáu, ngày 25/12/2026", (date(2026, 12, 25), False)),
        ("từ nay đến hết chủ nhật, ngày 27/12/2026", (date(2026, 12, 27), False)),
        ("trước *17h00 ngày 25**/12/2026*", (date(2026, 12, 25), False)),
        ("25/12/2026 (thứ 6), lúc 8h", (date(2026, 12, 25), False)),
        ("8h sáng ngày 25 tháng 12 năm 2026", (date(2026, 12, 25), False)),
        ("ngày 25 tháng 12", (date(2026, 12, 25), True)),
        ("trước 17h00 ngày 31/02/2027", (None, False)),
        ("10/12 đến 12/12", (None, False)),
        ("từ 8h ngày 10/12/2026 đến 17h ngày 12/12/2026", (None, False)),
        ("10-12/11/2026", (None, False)),
        ("01 - 13/03/2025", (None, False)),
        ("ngày 26, 27/11/2026", (None, False)),
        ("từ 01 đến 30 tháng 11 năm 2026", (None, False)),
        ("2-3 ngày", (None, False)),
        ("trong 3 ngày", (None, False)),
        ("9:30-11:30", (None, False)),
        ("14h00-16h00", (None, False)),
        ("tiết 1-3", (None, False)),
        ("tháng 11/2026", (None, False)),
        ("một tuần trước ngày 25/12/2026", (None, False)),
        ("trong vòng 15 ngày kể từ ngày 25/12/2026", (None, False)),
        ("sau ngày 25/12/2026", (None, False)),
    ],
)
def test_a_date_with_a_cue_is_normalized(value, expected):
    assert normalize_time_evidence(value, date(2026, 12, 1)) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("09g00, 28/04/26", date(2026, 4, 28)),
        ("21g00, 13/05/26", date(2026, 5, 13)),
        ("Cột 1: 09g00, 28/04/26; Cột 2:", date(2026, 4, 28)),
        ("; Cột 2: 11/12/2026", date(2026, 12, 11)),
        ("Cột 2: ngày 28/04/26", date(2026, 4, 28)),
        ("Cột 1: từ 9h ngày 10/12/2026", date(2026, 12, 10)),
        ("Cột 1:10/12/2026", date(2026, 12, 10)),
        ("09g00, 28/04/26; Cột", date(2026, 4, 28)),
        ("1: 10/12/26; 2:", date(2026, 12, 10)),
        ("Cột 1: sau ngày 10/12/2026", None),
        ("1: 10/12/26; 2: 11/12/26", None),
        ("11/12/26; 2", None),
        ("Cột 1: 10/12/26; Cột 2: 12h00", None),
        ("01/02/26 và 03/02/26", None),
        ("28/04/26 09:00", date(2026, 4, 28)),
        ("28.04.2026", date(2026, 4, 28)),
        ("28-04-2026", date(2026, 4, 28)),
        ("2026-04-28", None),
        ("tháng 01/26", None),
        ("1: 25/08/2026", date(2026, 8, 25)),
        ("10/12/2026; Cột 2", date(2026, 12, 10)),
        ("29/02/00", date(2000, 2, 29)),
        ("31/12/49", date(2049, 12, 31)),
        ("01/01/50", None),
        ("29/02/26", None),
        ("1: 04", None),
        ("Mã 1: 10/12/2026", None),
        ("10/12/26; Cột 2: 11/12/26", None),
        ("10/12/26; Cột 2: 11", None),
        ("10/12/26; Cột 2: K24", None),
        ("10-12/11/26", None),
        ("01/02/26/27", None),
    ],
)
def test_time_evidence_with_table_fragments(value, expected):
    assert normalize_time_evidence(value) == (expected, False)
