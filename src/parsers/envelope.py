"""Recognize exported mail whose headers were cut off and ended up in its text.

An extra blank line ends the headers early. The parser then reads the remaining
headers, and for a multipart message also every part and attachment, as the body.
"""

import re
from collections.abc import Iterator
from email.errors import MissingHeaderBodySeparatorDefect
from email.message import EmailMessage

_MAIL_HEADERS = {
    "authentication-results",
    "bcc",
    "cc",
    "content-disposition",
    "content-transfer-encoding",
    "content-type",
    "date",
    "delivered-to",
    "disposition-notification-to",
    "dkim-signature",
    "errors-to",
    "from",
    "importance",
    "in-reply-to",
    "message-id",
    "mime-version",
    "organization",
    "references",
    "reply-to",
    "return-path",
    "sender",
    "subject",
    "thread-index",
    "thread-topic",
    "to",
    "user-agent",
}
_MAIL_PREFIXES = ("arc-", "list-", "received", "resent-")
_PART_PREFIXES = ("content-", "mime-version", "x-")
_SINGLE_HEADERS = {"content-type", "date", "from", "subject", "to"}
_HEADER = re.compile(r"([!-9;-~]+):")
# A line of dashes alone separates paragraphs. A boundary has other characters too.
_BOUNDARY_AND_HEADER = re.compile(r"^--(?=\S*[^-\s])\S+[ \t]*\n[!-9;-~]+:", re.MULTILINE)


def has_complete_headers(message: EmailMessage) -> bool:
    """Return whether the headers of a message and of its text parts are complete.

    False means that headers or attachments may be part of the extracted text.
    A message without From has lost its start and is never complete. Examples of
    headers that the author wrote into a complete message are allowed.
    """
    if "From" not in message:
        return False
    return not any(_was_cut_off(part, outer=part is message) for part in _read_parts(message))


def _read_parts(part: EmailMessage) -> Iterator[EmailMessage]:
    """Yield the parts that extract_content can read, without attachments."""
    if part.get_content_disposition() == "attachment" or part.get_filename():
        return
    if part.is_multipart() and part.get_content_maintype() == "multipart":
        yield part
        for child in part.iter_parts():
            yield from _read_parts(child)
    elif part.get_content_type() in {"text/plain", "text/html"}:
        yield part


def _was_cut_off(part: EmailMessage, *, outer: bool) -> bool:
    """Return whether lost headers of this part, or of the outer message, are in its text."""
    own = {name.lower() for name in part.keys()}
    # Search the text as it was sent. Headers in encoded text belong to the author.
    text = (part.preamble or "") if part.is_multipart() else part.get_payload()
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    found = {
        name
        for name in _opening_headers(text)
        if name.startswith(_PART_PREFIXES)
        or (outer and (name in _MAIL_HEADERS or name.startswith(_MAIL_PREFIXES)))
    }
    if _ends_inside_header(part, text):
        return True
    if _declares_type(part):
        # Headers that were cut off are missing from the part. An example of the author,
        # such as an HTTP response, starts with a block that repeats a header of the part.
        single = own & _SINGLE_HEADERS
        first_block = re.split(r"\n\s*\n", text.lstrip("\n"), maxsplit=1)[0]
        return bool(found - single) and not single & _opening_headers(first_block)
    # Without a type the headers may be incomplete, so any sign of more is enough.
    return bool(
        found
        or _BOUNDARY_AND_HEADER.search(text)
        or any(isinstance(defect, MissingHeaderBodySeparatorDefect) for defect in part.defects)
    )


def _opening_headers(text: str) -> set[str]:
    """Return the lowercase header names before the first line of ordinary text."""
    names = set()
    for line in text.split("\n"):
        header = _HEADER.match(line)
        if header:
            names.add(header[1].lower())
        elif line.strip() and not line[0].isspace():  # An indented line continues a header.
            break
    return names


def _declares_type(part: EmailMessage) -> bool:
    """Return whether the part has one Content-Type that the parser understood."""
    types = part.get_all("Content-Type", [])
    return len(types) == 1 and types[0].split(";")[0].strip().lower() == part.get_content_type()


def _ends_inside_header(part: EmailMessage, text: str) -> bool:
    """Return whether the last header continues on the indented first line of the text.

    The header is unfinished, or the line starts with an encoded word such as =?UTF-8?B?...?=.
    """
    first = text.split("\n", 1)[0]
    if not part.keys() or not first.strip() or not first[0].isspace():
        return False
    *_, (_, value) = part.raw_items()
    return value.strip()[-1:] in {"", ",", ";"} or first.lstrip().startswith("=?")
