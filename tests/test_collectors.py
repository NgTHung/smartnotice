import gzip
import tracemalloc
import zlib

import httpx
import pytest
from smartnotice.collectors import web
from smartnotice.collectors.local import collect_email
from smartnotice.collectors.web import RobotsDenied, WebCollector
from smartnotice.io import read_jsonl


@pytest.fixture
def fake_clock(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(web.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    return clock


def test_robots_denial_prevents_page_request(fake_clock):
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="disallows"):
            WebCollector(client).fetch("https://example.invalid/private")
    assert requests == ["https://example.invalid/robots.txt"]


def test_the_requested_address_is_the_one_that_robots_rules_allow(fake_clock):
    requests = []

    def handler(request):
        requests.append(request.url.raw_path.decode())
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /a/\nDisallow: /a")
        return httpx.Response(200, html="<p>Notice</p>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        collector = WebCollector(client)
        collector.fetch("https://example.invalid/a/x/..")
        with pytest.raises(ValueError, match="disallows"):
            collector.fetch("https://example.invalid/a/../a")
    assert requests == ["/robots.txt", "/a/"]


def test_redirect_checks_destination_robots(fake_clock):
    requests = []

    def handler(request):
        url = str(request.url)
        requests.append(url)
        if request.url.host == "target.invalid":
            return httpx.Response(200, text="User-agent: *\nDisallow: /")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(302, headers={"location": "https://target.invalid/notice"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="disallows"):
            WebCollector(client).fetch("https://source.invalid/notice")
    assert "https://target.invalid/robots.txt" in requests
    assert "https://target.invalid/notice" not in requests


def test_crawl_delay_applies_to_robots_and_page_requests(fake_clock):
    times = []

    def handler(request):
        times.append(fake_clock[0])
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nCrawl-delay: 4")
        return httpx.Response(200, text="<p>Notice</p>", headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        collector = WebCollector(client, interval=2)
        assert collector.fetch("https://example.invalid/one")[0] == b"<p>Notice</p>"
        collector.fetch("https://example.invalid/two")
    assert times == [100, 104, 108]


@pytest.mark.parametrize("status", [403, 429, 500, 302])
def test_unavailable_robots_fails_closed(fake_clock, status):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status))) as client:
        with pytest.raises(httpx.HTTPStatusError):
            WebCollector(client).fetch("https://example.invalid/notice")


def test_response_size_is_bounded(fake_clock, monkeypatch):
    monkeypatch.setattr(web, "MAX_BYTES", 40)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=b"x" * 41, headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="exceeds"):
            WebCollector(client).fetch("https://example.invalid/notice")


def test_gzip_is_decoded_once(fake_clock):
    raw = "<article>Sinh viên đăng ký học phần.</article>".encode()

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(
            200,
            stream=httpx.ByteStream(gzip.compress(raw)),
            headers={"content-type": "text/html", "content-encoding": "gzip"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert WebCollector(client).fetch("https://example.invalid/notice")[0] == raw


def test_gzip_limit_uses_decoded_size(fake_clock, monkeypatch):
    monkeypatch.setattr(web, "MAX_BYTES", 100)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            stream=httpx.ByteStream(gzip.compress(b"x" * 101)),
            headers={"content-type": "text/html", "content-encoding": "gzip"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="exceeds"):
            WebCollector(client).fetch("https://example.invalid/notice")


def test_email_import_requires_consent_and_avoids_filename_metadata(tmp_path):
    path = tmp_path / "private-person-name.eml"
    path.write_bytes(b"From: person@example.invalid\n\nNotice")
    with pytest.raises(ValueError, match="consent"):
        collect_email(path, tmp_path / "raw", "", None)
    first = collect_email(path, tmp_path / "raw", "consent-001", None)
    second = collect_email(path, tmp_path / "raw", "consent-001", None)
    rows = read_jsonl(tmp_path / "raw/manifest.jsonl")
    assert len(rows) == 1
    assert first["path"] == second["path"]
    assert "private-person-name" not in str(rows)
    with pytest.raises(ValueError, match="conflicts"):
        collect_email(path, tmp_path / "raw", "different-consent", None)


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf")])
def test_invalid_intervals_are_rejected(interval):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        with pytest.raises(ValueError, match="interval"):
            WebCollector(client, interval=interval)


def test_request_rate_and_same_origin_redirects(fake_clock):
    times, requests = [], []

    def handler(request):
        requests.append(request.url.path)
        times.append(fake_clock[0])
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nRequest-rate: 2/10")
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return httpx.Response(
            200,
            text="<article>Notice</article>",
            headers={"content-type": "application/xhtml+xml; charset=utf-8"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        _, url = WebCollector(client).fetch("https://example.invalid/old")
    assert url == "https://example.invalid/new"
    assert requests == ["/robots.txt", "/old", "/new"] and times == [100, 105, 110]


@pytest.mark.parametrize(
    "location, message, expected_pages",
    [
        (None, "Location", 1),
        ("/loop", "Too many redirects", 6),
    ],
)
def test_redirect_failures_are_bounded(fake_clock, location, message, expected_pages):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": location} if location else {})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match=message):
            WebCollector(client).fetch("https://example.invalid/loop")
    assert len(paths) == 1 + expected_pages


@pytest.mark.parametrize("media_type", ["application/pdf", "", "application/not-html"])
def test_content_type_must_be_an_html_media_type(fake_clock, media_type):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, content=b"<p>HTML-like bytes</p>", headers={"content-type": media_type}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(web.UnsupportedContentError):
            WebCollector(client).fetch("https://example.invalid/notice")


def test_origin_preserves_explicit_port_zero():
    assert WebCollector.origin("https://example.invalid:0/notice") == "https://example.invalid:0"
    assert WebCollector.origin("http://example.invalid:0/notice") == "http://example.invalid:0"
    assert WebCollector.origin("https://example.invalid:443/notice") == "https://example.invalid"


def test_restricted_redirect_cannot_change_to_port_zero(fake_clock):
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/notice":
            return httpx.Response(302, headers={"location": "https://example.invalid:0/target"})
        return httpx.Response(200, text="<p>Notice</p>", headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(web.CollectionPolicyError, match="origin"):
            WebCollector(client).fetch(
                "https://example.invalid/notice", allowed_origin="https://example.invalid"
            )
    assert requests == ["https://example.invalid/robots.txt", "https://example.invalid/notice"]


def test_malformed_redirect_target_is_a_value_error(fake_clock):
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "https:\\\\other.invalid/notice"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="Invalid URL"):
            WebCollector(client).fetch("https://example.invalid/notice")
    assert requests == ["/robots.txt", "/notice"]


def _serve(body, headers, robots=None):
    """Return a client serving one page body as undecoded wire bytes, and its request log."""
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return robots or httpx.Response(404)
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))

    return httpx.Client(transport=httpx.MockTransport(handler)), requests


PAGE = "<article>Sinh viên đăng ký học phần.</article>".encode()


def test_repeated_content_type_headers_are_accepted(fake_clock):
    headers = [("content-type", "text/html"), ("content-type", "text/html; charset=utf-8")]
    client, _ = _serve(PAGE, headers)
    with client:
        assert WebCollector(client).fetch("https://example.invalid/notice")[0] == PAGE


@pytest.mark.parametrize(
    ("encoding", "body"),
    [
        ("x-gzip", gzip.compress(PAGE)),
        ("GZIP", gzip.compress(PAGE)),
        ("deflate", zlib.compress(PAGE)),
        ("deflate", zlib.compress(PAGE, wbits=-15)),
        ("deflate, gzip", gzip.compress(zlib.compress(PAGE))),
        ("identity", PAGE),
    ],
)
def test_supported_encodings_are_decoded(fake_clock, encoding, body):
    client, _ = _serve(body, {"content-type": "text/html", "content-encoding": encoding})
    with client:
        assert WebCollector(client).fetch("https://example.invalid/notice")[0] == PAGE


@pytest.mark.parametrize("encoding", ["br", "gzip, unknown"])
def test_unknown_encodings_are_rejected(fake_clock, encoding):
    client, _ = _serve(PAGE, {"content-type": "text/html", "content-encoding": encoding})
    with client:
        with pytest.raises(web.UnsupportedContentError, match="encoding"):
            WebCollector(client).fetch("https://example.invalid/notice")


def test_robots_rules_are_never_read_from_undecoded_bytes(fake_clock):
    robots = httpx.Response(
        200, headers={"content-encoding": "br"}, stream=httpx.ByteStream(b"compressed")
    )
    client, requests = _serve(PAGE, {"content-type": "text/html"}, robots)
    with client:
        with pytest.raises(web.UnsupportedContentError):
            WebCollector(client).fetch("https://example.invalid/notice")
    assert requests == ["/robots.txt"]


@pytest.mark.parametrize(
    "body", [b"not compressed", gzip.compress(PAGE)[:-12], gzip.compress(PAGE) * 2]
)
def test_damaged_compression_is_rejected(fake_clock, body):
    client, _ = _serve(body, {"content-type": "text/html", "content-encoding": "gzip"})
    with client:
        with pytest.raises(ValueError, match="compressed"):
            WebCollector(client).fetch("https://example.invalid/notice")


@pytest.mark.parametrize("layers", [1, 2])
def test_decompression_memory_is_bounded(fake_clock, layers):
    body = b"\0" * 60_000_000
    for _ in range(layers):
        body = gzip.compress(body)
    headers = {"content-type": "text/html", "content-encoding": ", ".join(["gzip"] * layers)}
    client, _ = _serve(body, headers)
    with client:
        tracemalloc.start()
        try:
            with pytest.raises(ValueError, match="exceeds"):
                WebCollector(client).fetch("https://example.invalid/notice")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert peak < 4 * web.MAX_BYTES


def test_media_type_is_checked_before_the_body_is_read(fake_clock):
    read = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            read.append(True)
            yield b"%PDF"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "application/pdf"}, stream=Body())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(web.UnsupportedContentError):
            WebCollector(client).fetch("https://example.invalid/notice")
    assert not read


@pytest.mark.parametrize(
    "target", ["ftp://example.invalid/x", "https://user:secret@example.invalid/x"]
)
def test_forbidden_redirect_targets_are_policy_errors(fake_clock, target):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": target})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(web.CollectionPolicyError) as error:
            WebCollector(client).fetch(
                "https://example.invalid/notice", allowed_origin="https://example.invalid"
            )
    assert "secret" not in str(error.value)


def test_robots_rules_are_read_again_after_a_day(fake_clock):
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            rule = "Allow" if calls.count("/robots.txt") == 1 else "Disallow"
            return httpx.Response(200, text=f"User-agent: *\n{rule}: /")
        return httpx.Response(200, html="ok")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        collector = WebCollector(client)
        collector.fetch("https://example.invalid/a")
        fake_clock[0] += 86_000
        collector.fetch("https://example.invalid/a")
        assert calls.count("/robots.txt") == 1
        fake_clock[0] += 401
        with pytest.raises(RobotsDenied):
            collector.fetch("https://example.invalid/a")
    assert calls.count("/robots.txt") == 2


@pytest.mark.parametrize("cut", ["/a", "/robots.txt"])
def test_an_error_while_reading_a_body_names_its_request(fake_clock, cut):
    class Cut(httpx.SyncByteStream):
        def __iter__(self):
            yield b"<p>"
            raise httpx.ReadError("cut off")  # HTTPX attaches no request here.

    def respond(request):
        if request.url.path == cut:
            return httpx.Response(200, headers={"content-type": "text/html"}, stream=Cut())
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(httpx.ReadError) as caught:
            WebCollector(client).fetch("https://example.invalid/a")
    assert caught.value.request.url.path == cut


def test_a_response_that_trickles_in_is_abandoned(fake_clock):
    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            while True:
                fake_clock[0] += 15
                yield b"x"

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=Trickle())

    started = fake_clock[0]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(httpx.ReadTimeout):
            WebCollector(client).fetch("https://example.invalid/a")
    assert fake_clock[0] - started <= 90
