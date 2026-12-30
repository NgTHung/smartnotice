"""Fetch explicit URLs with robots checks and a per-origin request interval."""

import math
import re
import string
import time
import zlib
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "SmartNoticeCoursework/0.1"
MAX_BYTES = 5 * 1024 * 1024
MAX_SECONDS = 60
ROBOTS_SECONDS = 24 * 3600
HTML_TYPES = {"text/html", "application/xhtml+xml"}
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_UNRESERVED = set(string.ascii_letters + string.digits + "-._~")
# RFC 3986 allows these and the unreserved characters in a path or query.
_LITERAL = "%/?:@!$&'()*+,;="


class CollectionPolicyError(ValueError):
    """Stop collection when robots or redirect scope forbids a request."""


class RobotsDenied(CollectionPolicyError):
    """Report a page that the site's robots rules exclude."""


class UnsupportedContentError(ValueError):
    """Reject a successful response that is not HTML or uses an unknown encoding."""


def _plain_escapes(text: str) -> str:
    """Give equivalent percent-encodings one spelling.

    Encoded separators such as %2F keep their encoding, because they change the meaning.
    A character that a URL cannot hold, such as a quotation mark, is encoded.
    """

    def respell(match: re.Match[str]) -> str:
        character = chr(int(match[1], 16))
        return character if character in _UNRESERVED else match[0].upper()

    return quote(_ESCAPE.sub(respell, text), safe=_LITERAL)


def _resolve_dots(path: str) -> str:
    segments = path.split("/")
    kept: list[str] = []
    for segment in segments:
        if segment == ".." and len(kept) > 1:  # The first entry is the root.
            kept.pop()
        elif segment not in {".", ".."}:
            kept.append(segment)
    if segments[-1] in {".", ".."}:
        kept.append("")
    return "/".join(kept)


def normalize_url(url: str) -> str:
    """Resolve dot segments and unify the percent-encoding, as in RFC 3986 section 6.2.2.

    Web servers resolve dot segments, so the result names the page that a request
    returns. Raise ValueError for a malformed URL.
    """
    parts = urlsplit(url)
    path = _resolve_dots(_plain_escapes(parts.path))
    return urlunsplit(parts._replace(path=path, query=_plain_escapes(parts.query)))


def is_robots(url: str) -> bool:
    """Report whether a request for this URL would read the robots rules.

    HTTPX decodes the path, so other spellings count.
    """
    try:
        return httpx.URL(normalize_url(url)).path == "/robots.txt"
    except (httpx.InvalidURL, ValueError):
        return False


def _inflate(body: bytes, wbits: int) -> bytes:
    """Undo one compression layer without expanding it past MAX_BYTES."""
    decoder = zlib.decompressobj(wbits)
    result = decoder.decompress(body, MAX_BYTES + 1)
    if len(result) > MAX_BYTES:
        raise ValueError(f"Response exceeds {MAX_BYTES} bytes after decompression")
    if not decoder.eof or decoder.unused_data:
        raise ValueError("Damaged compressed response")
    return result


def _decode(body: bytes, encodings: list[str]) -> bytes:
    """Undo Content-Encoding layers, listed in the order the server applied them."""
    if not body:
        return body
    try:
        for encoding in reversed(encodings):
            if encoding != "deflate":
                body = _inflate(body, zlib.MAX_WBITS | 16)
                continue
            try:
                body = _inflate(body, zlib.MAX_WBITS)
            except zlib.error:  # Some servers omit the zlib wrapper.
                body = _inflate(body, -zlib.MAX_WBITS)
    except zlib.error as exc:
        raise ValueError("Damaged compressed response") from exc
    return body


class WebCollector:
    """Apply robots rules before each page, including redirected destinations.

    Collection stops on unavailable robots rules except a 404 response. The
    largest of the configured interval, Crawl-delay and Request-rate spacing
    separates all requests. Robots rules are read again after ROBOTS_SECONDS.
    """

    def __init__(self, client: httpx.Client, interval: float = 2.0) -> None:
        """Borrow a client and require a finite request interval of at least one second."""
        if not math.isfinite(interval) or interval < 1:
            raise ValueError("The request interval must be at least one second")
        self.client = client
        self.interval = interval
        self.rules: dict[str, RobotFileParser] = {}
        self.rules_read: dict[str, float] = {}
        self.last_request: dict[str, float] = {}
        self.delays: dict[str, float] = {}

    @staticmethod
    def origin(url: str) -> str:
        """Return a normalized HTTP(S) origin, rejecting credentials and invalid ports."""
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Use a public HTTP(S) URL without embedded credentials")
        port = parsed.port
        host = parsed.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        suffix = (
            f":{port}"
            if port is not None and port != {"http": 80, "https": 443}[parsed.scheme]
            else ""
        )
        return f"{parsed.scheme}://{host}{suffix}"

    def _pause(self, seconds: float) -> None:
        """Wait between requests. Override to make the wait interruptible."""
        time.sleep(seconds)

    def _get(self, url: str, *, html_only: bool = False) -> httpx.Response:
        """Request one URL and return its decoded body, which is empty unless successful."""
        origin = self.origin(url)
        elapsed = time.monotonic() - self.last_request.get(origin, float("-inf"))
        self._pause(max(0, self.delays.get(origin, self.interval) - elapsed))
        self.last_request[origin] = time.monotonic()
        request_headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"}
        try:
            with self.client.stream(
                "GET", normalize_url(url), follow_redirects=False, headers=request_headers
            ) as response:
                body = self._read(response, html_only) if response.is_success else b""
                # The body is decoded; retaining compression headers decodes it twice.
                headers = response.headers.copy()
                for name in ("content-encoding", "content-length", "transfer-encoding"):
                    headers.pop(name, None)
                return httpx.Response(
                    response.status_code, headers=headers, content=body, request=response.request
                )
        except httpx.InvalidURL as exc:
            # HTTPX parses redirect targets while sending, and InvalidURL is
            # neither a ValueError nor an HTTPError.
            raise ValueError(f"Invalid URL or redirect target: {url}") from exc

    @staticmethod
    def _read(response: httpx.Response, html_only: bool) -> bytes:
        # Repeated Content-Type headers arrive joined by a comma.
        media_type = re.split("[;,]", response.headers.get("content-type", ""))[0]
        if html_only and media_type.strip().lower() not in HTML_TYPES:
            raise UnsupportedContentError("The web collector accepts HTML pages only")
        listed = response.headers.get("content-encoding", "").lower().split(",")
        encodings = [name for item in listed if (name := item.strip()) not in {"", "identity"}]
        if not {"gzip", "x-gzip", "deflate"}.issuperset(encodings):
            raise UnsupportedContentError("Unsupported content encoding")
        # Read wire bytes because HTTPX expands each chunk before its size can be checked.
        chunks, size, started = [], 0, time.monotonic()
        try:
            for chunk in response.stream:
                size += len(chunk)
                # Client timeouts apply to each read, so a slow sender never triggers them.
                if time.monotonic() - started > MAX_SECONDS:
                    raise httpx.ReadTimeout("Response took too long")
                if size > MAX_BYTES:
                    raise ValueError(f"Response exceeds {MAX_BYTES} bytes: {response.url}")
                chunks.append(chunk)
        except httpx.RequestError as exc:
            exc.request = response.request  # HTTPX sets it only for its own body readers.
            raise
        return _decode(b"".join(chunks), encodings)

    def _allowed(self, url: str) -> None:
        origin = self.origin(url)
        age = time.monotonic() - self.rules_read.get(origin, float("-inf"))
        if origin not in self.rules or age >= ROBOTS_SECONDS:
            robots_url = origin + "/robots.txt"
            response = self._get(robots_url)
            if response.status_code == 404:
                lines = ["User-agent: *", "Allow: /"]
            else:
                response.raise_for_status()
                lines = response.text.splitlines()
            parser = RobotFileParser(robots_url)
            parser.parse(lines)
            self.rules[origin] = parser
            self.rules_read[origin] = time.monotonic()
            crawl_delay = parser.crawl_delay(USER_AGENT) or parser.crawl_delay("*") or 0
            rate = parser.request_rate(USER_AGENT) or parser.request_rate("*")
            rate_delay = rate.seconds / rate.requests if rate and rate.requests else 0
            self.delays[origin] = max(self.interval, crawl_delay, rate_delay)
        # _get requests the same normalized URL, so no spelling can bypass the rules.
        if not self.rules[origin].can_fetch(USER_AGENT, normalize_url(url)):
            raise RobotsDenied(f"robots.txt disallows collection: {url}")

    def fetch(self, url: str, *, allowed_origin: str | None = None) -> tuple[bytes, str]:
        """Return decoded HTML bytes and the URL after at most five redirects.

        When supplied, allowed_origin is checked before any request, including
        destination robots requests. Policy failures raise CollectionPolicyError;
        non-HTML responses and unknown encodings raise UnsupportedContentError.
        Oversized or damaged bodies raise ValueError. HTTP errors propagate, and a
        body that takes over MAX_SECONDS raises httpx.ReadTimeout.
        """
        for _ in range(6):
            if allowed_origin is not None and self.origin(url) != self.origin(allowed_origin):
                raise CollectionPolicyError("Redirect or URL leaves the configured source origin")
            self._allowed(url)
            response = self._get(url, html_only=True)
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("Redirect has no Location header")
                try:
                    url = urljoin(url, location)
                    self.origin(url)
                except ValueError as exc:
                    raise CollectionPolicyError("Redirect target is not a permitted URL") from exc
                continue
            response.raise_for_status()
            return response.content, url
        raise ValueError("Too many redirects")
