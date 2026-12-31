"""Check the limits and headers that protect a publicly reachable service."""

import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import clients, spaces
from smartnotice.app.api import create_app
from smartnotice.app.clients import ClientLimit, client_key
from smartnotice.app.decisions import demo_decision
from smartnotice.app.errors import Busy, RateLimited
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

PROXY = "10.0.0.5"


def start(client, forwarded=None, **options):
    headers = {"X-Forwarded-For": forwarded} if forwarded else {}
    return client.post("/v1/demo", json={"empty": True} | options, headers=headers)


def bearer(response):
    return {"Authorization": "Bearer " + response.json()["token"]}


def proxied(limit, trusted=PROXY):
    app = ProxyHeadersMiddleware(create_app(clients=limit), trusted)
    return TestClient(app, client=(PROXY, 5000))


def test_one_address_cannot_take_the_sessions_of_another():
    client = proxied(ClientLimit(sessions=2))
    tokens = [start(client, "203.0.113.7") for _ in range(2)]
    assert [response.status_code for response in tokens] == [201, 201]
    refused = start(client, "203.0.113.7")
    assert (refused.status_code, refused.json()["code"]) == (429, "rate_limited")
    assert int(refused.headers["Retry-After"]) > 0
    assert "203.0.113.7" not in refused.text
    assert start(client, "198.51.100.9").status_code == 201

    assert client.delete("/v1/demo", headers=bearer(tokens[0])).status_code == 204
    assert start(client, "203.0.113.7").status_code == 201


def test_a_forged_forwarding_header_does_not_avoid_the_limit():
    # The proxy appends the address it saw. A client controls only what precedes it.
    client = proxied(ClientLimit(sessions=1))
    assert start(client, "1.1.1.1, 203.0.113.7").status_code == 201
    assert start(client, "2.2.2.2, 203.0.113.7").status_code == 429

    direct = proxied(ClientLimit(sessions=1), trusted="127.0.0.1")
    assert start(direct, "1.1.1.1").status_code == 201
    assert start(direct, "2.2.2.2").status_code == 429


def test_simultaneous_starts_cannot_exceed_the_limit():
    together = Barrier(2, timeout=10)
    waited = set()

    def predict(row):
        # Hold both demo sessions while they are built, after each passed the first check.
        thread = threading.get_ident()
        if thread not in waited:
            waited.add(thread)
            together.wait()
        return demo_decision(row)

    client = TestClient(create_app(predict=predict, clients=ClientLimit(sessions=1)))
    with ThreadPoolExecutor(2) as pool:
        codes = [r.status_code for r in pool.map(lambda _: start(client, empty=False), range(2))]
    assert sorted(codes) == [201, 429]


def test_the_service_forgets_clients_that_left():
    now = [0.0]
    limit = ClientLimit(clock=lambda: now[0])
    client = proxied(limit)
    start(client, "203.0.113.7")
    now[0] = 3600
    start(client, "198.51.100.9")
    assert list(limit.recent) == ["198.51.100.9"]


def test_session_starts_are_limited_even_when_each_session_is_closed():
    client = TestClient(create_app(clients=ClientLimit(starts=3)))
    for _ in range(3):
        token = start(client).json()["token"]
        client.delete("/v1/demo", headers={"Authorization": "Bearer " + token})
    assert start(client).json()["code"] == "rate_limited"


def test_a_full_service_does_not_use_up_the_starts_of_a_client(monkeypatch):
    monkeypatch.setattr(spaces, "MAX_SESSIONS", 1)
    client = proxied(ClientLimit(starts=1))
    first = start(client, "203.0.113.7")
    codes = {start(client, "198.51.100.9").json()["code"] for _ in range(3)}
    assert codes == {"busy"}
    client.delete("/v1/demo", headers=bearer(first))
    assert start(client, "198.51.100.9").status_code == 201
    assert start(client, "198.51.100.9").status_code == 503


def test_a_start_that_loses_the_last_slot_is_not_counted(monkeypatch):
    monkeypatch.setattr(spaces, "MAX_SESSIONS", 1)
    together = Barrier(2, timeout=10)
    waited = set()

    def predict(row):
        thread = threading.get_ident()
        if thread not in waited:
            waited.add(thread)
            together.wait()
        return demo_decision(row)

    limit = ClientLimit()
    client = TestClient(create_app(predict=predict, clients=limit))
    with ThreadPoolExecutor(2) as pool:
        codes = [r.status_code for r in pool.map(lambda _: start(client, empty=False), range(2))]
    assert sorted(codes) == [201, 503]
    assert [len(recent) for recent in limit.recent.values()] == [1]


def test_a_start_can_replace_a_session_at_every_limit(monkeypatch):
    monkeypatch.setattr(spaces, "MAX_SESSIONS", 1)
    client = TestClient(create_app(clients=ClientLimit(sessions=1, starts=2)))
    old = start(client)
    assert start(client).status_code == 429
    new = start(client, replaces=old.json()["token"], empty=False)
    assert new.status_code == 201
    assert client.get("/v1/timeline", headers=bearer(old)).status_code == 401
    assert client.get("/v1/timeline", headers=bearer(new)).status_code == 200
    # A replacement still counts as a start, because it costs the same work.
    again = start(client, replaces=new.json()["token"])
    assert again.json()["code"] == "rate_limited"
    assert client.get("/v1/timeline", headers=bearer(new)).status_code == 200


def test_a_failed_start_is_not_counted_and_keeps_the_replaced_demo():
    def broken(row):
        raise RuntimeError("private-detail")

    client = TestClient(create_app(predict=broken, clients=ClientLimit(sessions=1, starts=2)))
    old = start(client)
    for _ in range(3):
        failed = start(client, replaces=old.json()["token"], empty=False)
        assert (failed.status_code, failed.json()["code"]) == (503, "model_unavailable")
    assert client.get("/v1/timeline", headers=bearer(old)).status_code == 200
    assert start(client, replaces=old.json()["token"]).status_code == 201


def test_replacing_a_foreign_or_unknown_session_frees_no_place():
    client = proxied(ClientLimit(sessions=1))
    other = start(client, "198.51.100.9")
    start(client, "203.0.113.7")
    for token in (other.json()["token"], "unknown"):
        assert start(client, "203.0.113.7", replaces=token).status_code == 429
    assert client.get("/v1/timeline", headers=bearer(other)).status_code == 200


def test_the_start_window_slides_and_forgets_old_clients():
    now = [1000.0]
    limit = ClientLimit(starts=2, clock=lambda: now[0])
    limit.admit("a", 0)
    now[0] += 600
    limit.admit("a", 0)
    with pytest.raises(RateLimited) as refused:
        limit.admit("a", 0)
    assert refused.value.retry_after == 3000
    limit.admit("b", 0)
    now[0] += 3000
    limit.admit("a", 0)
    now[0] += 3600
    limit.purge()
    assert not limit.recent


def test_a_refused_start_does_not_extend_the_wait():
    now = [0.0]
    limit = ClientLimit(sessions=1, starts=1, clock=lambda: now[0])
    for _ in range(5):
        with pytest.raises(RateLimited):
            limit.admit("a", 1)
    limit.admit("a", 0)
    for _ in range(5):
        with pytest.raises(RateLimited):
            limit.admit("a", 0)
    now[0] += 3600
    limit.admit("a", 0)


def send(client, opened, forwarded, text="Nộp đơn | K24"):
    headers = bearer(opened) | {"X-Forwarded-For": forwarded}
    body = {"kind": "web", "stream": "course", "text": text}
    return client.post("/v1/notices", json=body, headers=headers)


def test_new_demos_do_not_reset_the_hourly_submissions():
    now = [0.0]
    client = proxied(ClientLimit(submissions=2, clock=lambda: now[0]))
    for text in ("Nộp đơn | K24", "Văn bản tự do"):  # Extracting an unusable notice counts too.
        send(client, start(client, "203.0.113.7"), "203.0.113.7", text)
    refused = send(client, start(client, "203.0.113.7"), "203.0.113.7")
    assert (refused.status_code, refused.json()["code"]) == (429, "rate_limited")
    assert int(refused.headers["Retry-After"]) == 3600
    assert send(client, start(client, "198.51.100.9"), "198.51.100.9").status_code == 200
    now[0] = 3600
    assert send(client, start(client, "203.0.113.7"), "203.0.113.7").status_code == 200


def test_repeated_notices_do_not_use_up_the_submissions():
    client = proxied(ClientLimit(submissions=2))
    opened = start(client, "203.0.113.7")
    for _ in range(4):  # A watcher sends its whole folder at every poll.
        for text in ("Nộp đơn | K24", "Nộp học phí | K24"):
            assert send(client, opened, "203.0.113.7", text).status_code == 200
    refused = send(client, opened, "203.0.113.7", "Đăng ký học phần | K24")
    assert refused.json()["code"] == "rate_limited"


def test_a_busy_service_does_not_use_up_the_submissions():
    limit = ClientLimit(submissions=1)
    space = spaces.Workspace(tracker=None, client="a")
    demos = spaces.Spaces(demo_decision, limit)
    for _ in range(3):
        with pytest.raises(Busy), demos.one_submission(space), demos.one_extraction(space):
            raise Busy("full")
    with demos.one_submission(space), demos.one_extraction(space):
        assert limit.unfinished == {"a": 1}
    assert not limit.unfinished
    with pytest.raises(RateLimited), demos.one_extraction(space):
        pass


def test_unfinished_submissions_are_limited_per_client_and_in_total(monkeypatch):
    monkeypatch.setattr(clients, "MAX_PENDING", 3)
    limit = ClientLimit(pending=2)
    limit.begin("a")
    limit.begin("a")
    with pytest.raises(RateLimited):
        limit.begin("a")
    limit.begin("b")
    with pytest.raises(Busy):
        limit.begin("c")
    limit.finish("a")
    limit.begin("c")
    assert limit.unfinished == {"a": 1, "b": 1, "c": 1}


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::9", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
        (None, "unknown"),
    ],
)
def test_addresses_of_one_subscriber_share_a_key(host, key):
    assert client_key(host) == key


def test_a_private_address_hints_at_an_untrusted_proxy(caplog):
    client = proxied(ClientLimit(sessions=1), trusted="127.0.0.1")
    start(client, "203.0.113.7")
    assert not caplog.records
    start(client, "198.51.100.9")
    assert "FORWARDED_ALLOW_IPS" in caplog.text
    assert PROXY not in caplog.text and "198.51.100.9" not in caplog.text


def test_the_proxy_hint_is_logged_at_most_once_an_hour(caplog):
    now = [0.0]
    limit = ClientLimit(sessions=1, clock=lambda: now[0])
    for seconds, records in ((0, 1), (3599, 1), (3600, 2)):
        now[0] = seconds
        for client in ("10.0.0.5", "10.0.0.6"):
            with pytest.raises(RateLimited):
                limit.check(client, 1)
        assert len(caplog.records) == records


def test_a_public_address_gives_no_proxy_hint(caplog):
    # Python treats the documentation ranges as private, so this is a real public address.
    client = proxied(ClientLimit(sessions=1))
    assert [start(client, "8.8.8.8").status_code for _ in range(2)] == [201, 429]
    assert not caplog.records


@pytest.mark.parametrize(
    ("name", "field", "default", "highest"),
    [
        ("SMARTNOTICE_CLIENT_SESSIONS", "sessions", 32, 64),
        ("SMARTNOTICE_CLIENT_STARTS", "starts", 600, 10000),
        ("SMARTNOTICE_DEMO_SUBMISSIONS", "submissions", 120, 10000),
        ("SMARTNOTICE_DEMO_PENDING", "pending", 8, 16),
    ],
)
def test_the_limits_come_from_the_environment(monkeypatch, name, field, default, highest):
    monkeypatch.delenv(name, raising=False)
    assert getattr(ClientLimit.from_env(), field) == default
    monkeypatch.setenv(name, "")
    assert getattr(ClientLimit.from_env(), field) == default
    for value in ("1", f" {highest} "):
        monkeypatch.setenv(name, value)
        assert getattr(ClientLimit.from_env(), field) == int(value)
    for value in ("0", str(highest + 1), "-1", "many", "1.5"):
        monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match=name) as error:
            ClientLimit.from_env()
        assert value not in str(error.value).split()


def isolated(tmp_path, **settings):
    """Return an environment without the operator's settings, database or key."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SMARTNOTICE_")}
    env["SMARTNOTICE_STORE"] = str(tmp_path / "workspaces.sqlite3")
    env["SMARTNOTICE_DATABASE"] = str(tmp_path / "smartnotice.sqlite3")
    return env | settings


def test_a_wrong_limit_stops_the_default_service(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "from smartnotice.app.api import app"],
        env=isolated(tmp_path, SMARTNOTICE_CLIENT_SESSIONS="0"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "SMARTNOTICE_CLIENT_SESSIONS" in result.stderr.splitlines()[-1]


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/", 200),
        ("GET", "/app.js", 200),
        ("GET", "/health", 200),
        ("GET", "/v1/timeline", 401),
        ("GET", "/missing", 404),
        ("POST", "/v1/notices", 413),
    ],
)
def test_every_response_carries_the_security_headers(method, path, status):
    client = TestClient(create_app())
    headers = {"Content-Length": "750001"} if status == 413 else {}
    response = client.request(method, path, headers=headers)
    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy


def test_the_api_reference_pages_are_off_by_default():
    client = TestClient(create_app())
    for path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
        response = client.get(path)
        assert response.status_code == 404 and response.json()["code"] == "not_found"
        assert "Content-Security-Policy" in response.headers
    assert client.get("/openapi.json").status_code == 200
    assert 'href="/docs"' not in client.get("/").text


def test_the_api_reference_pages_may_load_their_scripts_when_enabled():
    client = TestClient(create_app(api_reference=True))
    for path in ("/docs", "/redoc"):
        response = client.get(path)
        assert response.status_code == 200 and "cdn.jsdelivr.net" in response.text
        assert "Content-Security-Policy" not in response.headers
        assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" in client.get("/").headers


@pytest.mark.parametrize(
    ("value", "status"), [(None, 404), ("", 404), ("0", 404), ("1", 200), ("yess", None)]
)
def test_the_default_service_reads_the_api_reference_setting(tmp_path, value, status):
    env = isolated(tmp_path)
    if value is not None:
        env["SMARTNOTICE_API_REFERENCE"] = value
    code = (
        "from fastapi.testclient import TestClient; from smartnotice.app.api import app; "
        "print(TestClient(app).get('/docs').status_code)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    if status is None:
        assert result.returncode == 1
        last = result.stderr.splitlines()[-1]
        assert "SMARTNOTICE_API_REFERENCE" in last and value not in last
    else:
        assert result.stdout.strip() == str(status), result.stderr
