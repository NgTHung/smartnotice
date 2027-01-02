"""Check that headers and attachments of a broken export never reach an upload."""

from base64 import b64encode, encodebytes
from hashlib import sha256, sha384, sha512

import pytest
from smartnotice.agent.errors import MailRejected
from smartnotice.agent.messages import prepare_upload

OUTER = [
    "Message-ID: <1@example.invalid>",
    "From: Phòng Đào tạo <office@example.invalid>",
    "To: Trần Thị Bích <20999999@student.hcmus.edu.vn>",
    "Subject: Private subject\n with a second line",
    "Date: Wed, 30 Dec 2026 08:00:00 +0700",
    "MIME-Version: 1.0",
]
MULTIPART = 'Content-Type: multipart/mixed; boundary="outer"'
PART_HEADERS = [
    "Content-Language: vi",
    "Content-Location: private-location",
    "X-Part: private-part",
    "Content-Type: text/plain;\n charset=utf-8",
]
NOTICE = "Chào Trần Thị Bích, nộp đơn trước 05/01/2027."
ATTACHMENT = [
    "Content-Type: text/plain; charset=utf-8",
    "Content-Disposition: attachment; filename=private.txt",
]
MARKERS = (
    "rivate",
    "second line",
    "Bích",
    "20999999",
    "office",
    "Content-",
    "MIME-",
    "Message-ID",
    "From:",
    "Date:",
    "outer",
    "inner",
)
HTTP_LINES = (
    "Content-Type: application/json\nContent-Disposition: attachment; filename=bai-tap.json"
)
FORM = (
    "Ví dụ một biểu mẫu:\n--form\nContent-Disposition: form-data; name=mssv\n\n123\n"
    "--form\nContent-Type: text/plain\n\nbai tap\n--form--"
)


def block(headers, body, blank=None):
    """Join headers and body, with an extra blank line after the header at index blank."""
    lines = [header + "\n" * (1 + (index == blank)) for index, header in enumerate(headers)]
    return "".join(lines) + "\n" + body


def parts(boundary, *bodies):
    return "".join(f"--{boundary}\n{body}\n" for body in bodies) + f"--{boundary}--\n"


def body(nested, part_headers=PART_HEADERS, *, part_blank=None, attachment_blank=None):
    notice = block(part_headers, NOTICE, part_blank)
    if nested:
        first = next(header for header in part_headers if not header.startswith("Content-Type"))
        notice = block(
            [first, 'Content-Type: multipart/alternative; boundary="inner"'],
            parts("inner", notice),
        )
    return parts("outer", notice, block(ATTACHMENT, "Private attachment", attachment_blank))


def prepared(text, newline="\n", bom=b""):
    """Return the upload as JSON, or None when the agent refuses the message."""
    try:
        upload = prepare_upload(bom + text.replace("\n", newline).encode(), b"k" * 32)
    except MailRejected as error:
        assert error.code == "unreadable"
        return None
    return upload.model_dump_json()


def assert_private(sent):
    assert sent is None or not [marker for marker in MARKERS if marker in sent]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("type_first", [False, True])
@pytest.mark.parametrize("first_part_header", range(len(PART_HEADERS)))
def test_a_blank_line_between_outer_headers_uploads_nothing_private(
    newline, bom, nested, type_first, first_part_header
):
    headers = [MULTIPART, *OUTER] if type_first else [*OUTER, MULTIPART]
    rotated = PART_HEADERS[first_part_header:] + PART_HEADERS[:first_part_header]
    content = body(nested, rotated)
    for blank in range(len(headers) - 1):
        assert prepared(block(headers, content, blank), newline, bom) is None
    # The last position only adds an empty line before the body.
    for blank in (None, len(headers) - 1):
        sent = prepared(block(headers, content, blank), newline, bom)
        assert "trước 05/01/2027." in sent
        assert_private(sent)


@pytest.mark.parametrize("nested", [False, True])
def test_a_blank_line_between_part_headers_uploads_nothing_private(nested):
    headers = [*OUTER, MULTIPART]
    for blank in range(len(PART_HEADERS)):
        assert_private(prepared(block(headers, body(nested, part_blank=blank))))
    for blank in range(len(ATTACHMENT)):
        assert_private(prepared(block(headers, body(nested, attachment_blank=blank))))


@pytest.mark.parametrize("nested", [False, True])
def test_a_blank_line_anywhere_uploads_nothing_private(nested):
    headers = [*OUTER[:2], OUTER[2] + ",\n Private <other@example.invalid>", *OUTER[3:], MULTIPART]
    lines = block(headers, body(nested)).split("\n")
    for index in range(1, len(lines)):
        assert_private(prepared("\n".join([*lines[:index], "", *lines[index:]])))


@pytest.mark.parametrize("encoding", ["base64", "quoted-printable"])
@pytest.mark.parametrize("in_part", [False, True])
def test_a_body_whose_encoding_was_cut_off_is_refused(encoding, in_part):
    # Redaction cannot see a name in text that was never decoded.
    encoded = {"base64": b64encode(NOTICE.encode()).decode(), "quoted-printable": "B=C3=ADch"}
    headers = ["Content-Type: text/plain; charset=utf-8", f"Content-Transfer-Encoding: {encoding}"]
    if in_part:
        raw = block([*OUTER, MULTIPART], parts("outer", block(headers, encoded[encoding], 0)))
    else:
        raw = block([*OUTER, *headers], encoded[encoding], len(OUTER))
    assert prepared(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        # The blank line splits one folded header.
        block([*OUTER, MULTIPART], parts("outer", "Content-Type: text/plain;\n\n name=p.txt\n\nX")),
        # A part starts with the blank line.
        block([*OUTER, MULTIPART], parts("outer", "\n" + block(ATTACHMENT, "Private"))),
        # The type cannot be parsed, so the parser reads the envelope as plain text.
        block([*OUTER, "Content-Type: multipart"], body(False)),
        # The boundary of the outer type is missing.
        block([*OUTER, "Content-Type: multipart/mixed"], body(False)),
        # A quoted mail follows the headers that were cut off.
        block(
            [OUTER[1], "Content-Type: text/plain"],
            "Subject: Private\nCc: =?UTF-8?B?QsOtY2g=?= <b@example.invalid>\n\n"
            f"From: a@example.invalid\nSent: Monday\nSubject: Private\n\n{NOTICE}",
        ),
        # The blank line splits an encoded subject, with and without a type.
        block([OUTER[1], "Content-Type: text/plain", "Subject: a"], " =?UTF-8?B?QsOtY2g=?=\n\nX"),
        block([OUTER[1], "Subject: a"], " =?UTF-8?B?QsOtY2g=?=\n\nX"),
        # The file starts inside the headers of an encoded attachment.
        block(["Content-Transfer-Encoding: base64"], b64encode(b"Private").decode()),
        block(["Subject: Private"], NOTICE),
        # The start of the file is missing.
        block(PART_HEADERS, NOTICE + "\n--outer\n" + block(ATTACHMENT, "Private")),
        # A line that is no header ends the headers early.
        block([OUTER[0], "wrapped subject", *OUTER[1:]], NOTICE),
        # An unknown part header follows a boundary in a mail without a type.
        block(OUTER, "Nộp đơn.\n--outer\nX-Unknown:\n private\n\nPrivate"),
        # Each header is followed by an empty line.
        "\n\n".join([OUTER[0], "Unknown: 1", *OUTER[1:], MULTIPART, body(False)]),
    ],
    ids=[
        "folded",
        "part",
        "type",
        "boundary",
        "quoted",
        "subject",
        "untyped-subject",
        "attachment",
        "sender",
        "start",
        "line",
        "unknown",
        "doubled",
    ],
)
def test_other_broken_exports_are_refused(raw):
    assert prepared(raw) is None


@pytest.mark.parametrize(
    "text",
    [
        f"Bài tập 3. Máy chủ trả về:\n{HTTP_LINES}\nNộp trước 05/01/2027.",
        HTTP_LINES,
        FORM,
        "Gõ Content-Type: text/plain vào phần trả lời.\nContent-Type: text/plain",
        "Date: 05/01/2027\nVenue: I.23",
        "Reminder:\n\nDate: 05/01/2027\nVenue: I.23",
    ],
    ids=["http", "only-http", "form", "prose", "event", "event-after-heading"],
)
@pytest.mark.parametrize("in_part", [False, True])
def test_examples_of_the_author_stay_readable(text, in_part):
    headers = [*OUTER, "Content-Type: text/plain; charset=utf-8"]
    raw = block(headers, text)
    if in_part:
        raw = block([*OUTER, MULTIPART], parts("outer", block(headers[-1:], text)))
    assert prepare_upload(raw.encode(), b"k" * 32).text == text


@pytest.mark.parametrize("kind", ["plain", "html"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_text_that_was_never_decoded_is_refused(kind, newline):
    encoded = encodebytes((NOTICE * 3).encode()).decode()
    typed = f"Content-Type: text/{kind}; charset=utf-8"
    assert prepared(block([*OUTER, typed], encoded), newline) is None
    assert prepared(block([*OUTER, typed], "Nộp đơn.\n" + encoded + "Hết."), newline) is None


def test_hash_values_links_and_long_words_stay_readable():
    hashes = [function(b"bai tap").hexdigest() for function in (sha256, sha384, sha512)]
    lines = [*hashes, *hashes, "https://example.invalid/" + "a" * 52, "a" * 76, "Nộp đơn."]
    text = "\n".join(lines)
    raw = block([*OUTER, "Content-Type: text/plain; charset=utf-8"], text)
    assert prepare_upload(raw.encode(), b"k" * 32).text == text


def test_an_attached_message_or_file_is_not_searched():
    attached = block(ATTACHMENT, HTTP_LINES)
    message = block(["Content-Type: message/rfc822"], block([OUTER[0]], "Subject: Private"))
    notice = block(PART_HEADERS, NOTICE)
    sent = prepared(block([*OUTER, MULTIPART], parts("outer", notice, attached, message)))
    assert "trước 05/01/2027." in sent
    assert_private(sent)


@pytest.mark.parametrize(
    "text",
    [
        "Nop don truoc 05/01/2027.\nLink: https://example.invalid/a",
        "Lich thi\n--------\nPhong: I.23",
        "Xem thu sau.\n-- Hoa\nEmail: lien he van phong",
    ],
)
def test_a_plain_mail_without_a_content_type_stays_readable(text):
    assert prepare_upload(block(OUTER, text).encode(), b"k" * 32).text == text


@pytest.mark.parametrize(
    "header",
    [
        "Subject: a",
        "Received: by b",
        "Received-SPF: pass",
        "Content-Language: vi",
        "Thread-Topic: a",
        "List-Id: a",
        "ARC-Seal: a",
        "Resent-To: a",
        "Organization: a",
        "Disposition-Notification-To: a",
        "Errors-To: a",
        "Importance: high",
    ],
)
def test_a_plain_mail_whose_body_starts_with_a_header_is_refused(header):
    assert prepared(block(OUTER, f"{header}\n\nNop don.")) is None
