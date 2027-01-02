"""Locate email evidence without treating paired prose delimiters as addresses."""

import re
import unicodedata
from dataclasses import dataclass

EMAIL = re.compile(
    r"[\w.!#$%&'*+/=?^`{|}~-]+@[^\W_]+(?:[-][^\W_]+)*(?:\.[^\W_]+(?:[-][^\W_]+)*)+", re.UNICODE
)

# Keep the original pattern for research offsets. The mail agent recognizes more
# address forms, including quoted local parts and bracketed IP literals.
_LOCAL = r"[\w.!#$%&'*+/=?^\x60{|}~-]"
_QUOTED = r'"(?:[^"\\\r\n]|\\[^\r\n]){0,64}"'
_LABEL = r"[^\W_](?:(?:[^\W_]|-){0,61}[^\W_])?"
_PERSONAL_EMAIL = re.compile(
    rf"(?:{_QUOTED}|(?<!{_LOCAL}){_LOCAL}{{1,64}}+)"
    rf"@(?:{_LABEL}(?:\.{_LABEL})+(?![\w-]|\.[\w-])|\[[a-zA-Z0-9:._-]{{1,255}}\])"
)
EMAIL_LIKE = re.compile(
    rf"(?:{_QUOTED}|(?<!{_LOCAL}){_LOCAL}+)"
    r"@[\w-]+(?:\.[\w-]+)+"
)


@dataclass(frozen=True)
class EmailAddress:
    """An address and its end-exclusive Unicode offsets into the supplied text."""

    start: int
    end: int
    address: str


def normalize_email(address: str) -> str:
    """Return NFC with surrounding whitespace removed and both parts case-folded.

    Local-part case folding follows SmartNotice's existing policy comparison;
    it does not claim that differently cased mailboxes are universally equivalent.
    """
    return unicodedata.normalize("NFC", address.strip()).casefold()


def find_email_addresses(text: str, *, personal_mail: bool = False) -> list[EmailAddress]:
    """Find normalized addresses while retaining exact replacement offsets.

    Matching pairs of Markdown emphasis, quotes, equals signs, or slashes are
    external delimiters. Unpaired special characters remain in the local part.
    The returned offsets refer to the original input. Personal mail also recognizes
    quoted local parts, domain labels with adjacent hyphens, and address literals.
    """
    addresses = []
    pattern = _PERSONAL_EMAIL if personal_mail else EMAIL
    for match in pattern.finditer(text):
        start, end = match.span()
        opening = re.match(r"[*_'=/`]+", match.group())
        if opening:
            local_length = match.group().rindex("@")
            for length in range(min(len(opening[0]), local_length - 1), 0, -1):
                if text.startswith(opening[0][:length][::-1], end):
                    start += length
                    break
        addresses.append(EmailAddress(start, end, normalize_email(text[start:end])))
    return addresses
