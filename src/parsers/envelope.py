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
    "dkim-signature",
    "from",
    "in-reply-to",
    "list-id",
    "list-unsubscribe",
    "message-id",
    "mime-version",
    "received",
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
_PART_HEADERS = ("content-", "mime-version", "x-")
_SINGLE_HEADERS = {"content-type", "date", "from", "subject", "to"}
_HEADER = re.compile(r"([!-9;-~]+):")
# A line of dashes alone separates paragraphs. A boundary has other characters too.
_BOUNDARY_AND_HEADER = re.compile(r"^--(?=\S*[^-\s])\S+[ \t]*\n[!-9;-~]+:", re.MULTILINE)


def has_complete_headers(message: EmailMessage) -> bool:
    """Return whether the headers of a message and of its text parts are complete.

    False means that headers or attachments may be part of the extracted text.
    Examples of headers that the author wrote into a complete message are allowed.
    """
    if _MAIL_HEADERS.isdisjoint(name.lower() for name in message.keys()):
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
        if name.startswith(_PART_HEADERS) or (outer and name in _MAIL_HEADERS)
    }
    if _declares_type(part) and (not outer or "from" in own):
        # Headers that were cut off continue the part's own headers. An example of the
        # author, such as an HTTP response, repeats a header that occurs only once.
        repeated = found & own & _SINGLE_HEADERS
        return bool(found and not repeated) or _ends_inside_header(part, text)
    # Without a type or a sender the headers are incomplete, so any sign of more is enough.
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
    """Return whether an unfinished last header continues on the first line of the text."""
    *_, (_, value) = part.raw_items()
    first = text.split("\n", 1)[0]
    return value.strip()[-1:] in {"", ",", ";"} and bool(first.strip()) and first[0].isspace()
