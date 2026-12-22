"""Check the limits and headers that protect a publicly reachable service."""

import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from smartnotice.app.api import create_app
from smartnotice.app.clients import ClientLimit, client_key
from smartnotice.app.decisions import demo_decision
from smartnotice.app.errors import RateLimited
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

PROXY = "10.0.0.5"


def start(client, forwarded=None, **options):
    headers = {"X-Forwarded-For": forwarded} if forwarded else {}
    return client.post("/v1/sessions", json=options, headers=headers)


def proxied(limit, trusted="10.0.0.0/8"):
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

    bearer = {"Authorization": "Bearer " + tokens[0].json()["token"]}
    assert client.delete("/v1/session", headers=bearer).status_code == 204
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
        codes = [r.status_code for r in pool.map(lambda _: start(client, demo=True), range(2))]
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
        client.delete("/v1/session", headers={"Authorization": "Bearer " + token})
    assert start(client).json()["code"] == "rate_limited"


def test_guessing_workspace_keys_counts_as_starting_sessions():
    client = TestClient(create_app(clients=ClientLimit(starts=2)))
    codes = [start(client, key="x" * 32).status_code for _ in range(3)]
    assert codes == [404, 404, 429]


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


def test_a_public_address_gives_no_proxy_hint(caplog):
    # Python treats the documentation ranges as private, so this is a real public address.
    client = proxied(ClientLimit(sessions=1))
    assert [start(client, "8.8.8.8").status_code for _ in range(2)] == [201, 429]
    assert not caplog.records


def test_the_limit_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("SMARTNOTICE_CLIENT_SESSIONS", raising=False)
    assert ClientLimit.from_env().sessions == 32
    monkeypatch.setenv("SMARTNOTICE_CLIENT_SESSIONS", "")
    assert ClientLimit.from_env().sessions == 32
    for value in ("1", " 64 "):
        monkeypatch.setenv("SMARTNOTICE_CLIENT_SESSIONS", value)
        assert ClientLimit.from_env().sessions == int(value)
    for value in ("0", "65", "-1", "many", "1.5"):
        monkeypatch.setenv("SMARTNOTICE_CLIENT_SESSIONS", value)
        with pytest.raises(ValueError, match="SMARTNOTICE_CLIENT_SESSIONS") as error:
            ClientLimit.from_env()
        assert value not in str(error.value).split()


def test_a_wrong_limit_stops_the_default_service():
    result = subprocess.run(
        [sys.executable, "-c", "import smartnotice.app.api"],
        env=os.environ | {"SMARTNOTICE_CLIENT_SESSIONS": "0"},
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


def test_the_api_reference_pages_may_load_their_scripts():
    client = TestClient(create_app())
    for path in ("/docs", "/redoc"):
        response = client.get(path)
        assert response.status_code == 200 and "cdn.jsdelivr.net" in response.text
        assert "Content-Security-Policy" not in response.headers
        assert response.headers["X-Content-Type-Options"] == "nosniff"
