"""Check account storage, login endpoints and the account CLI with invented credentials."""

import io
import json
import re
import sqlite3
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Semaphore

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import accounts as module
from smartnotice.app import api as service
from smartnotice.app.accounts import LOGIN_SECONDS, Accounts, LoginThrottle, login_required_from_env
from smartnotice.app.api import create_app
from smartnotice.app.clients import ClientLimit, client_key
from smartnotice.app.store import Store
from smartnotice.app.vault import create_key_file
from smartnotice.cli import main

USER = "student-01"
PASSWORD = "mật khẩu thử nghiệm"
OTHER = "another invented phrase"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def cheap_hashes(monkeypatch):
    """Lower the work factor: these tests check behavior, not resistance to guessing."""
    monkeypatch.setattr(module, "SCRYPT", (2**4, 8, 1))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def accounts(tmp_path, clock):
    result = Accounts(tmp_path / "private" / "accounts.sqlite3", clock=clock)
    result.add(USER, PASSWORD)
    return result


@pytest.fixture
def client(accounts):
    with TestClient(create_app(accounts=accounts, require_login=True)) as api:
        yield api


def _login(client, username=USER, password=PASSWORD):
    return client.post("/v1/auth/login", json={"username": username, "password": password})


def _bearer(response):
    assert response.is_success, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


def _start(client, login):
    return _bearer(client.post("/v1/sessions", json={}, headers=login))


def _refused(response, status, code):
    assert (response.status_code, response.json()["code"]) == (status, code)


def test_file_holds_neither_password_nor_login_token(accounts):
    token = accounts.login(USER, PASSWORD)
    raw = accounts.path.read_bytes()
    assert PASSWORD.encode() not in raw and token.encode() not in raw


def test_equal_passwords_get_different_hashes(accounts):
    accounts.add("student-02", PASSWORD)
    with accounts._db() as db:
        hashes = {row[0] for row in db.execute("SELECT password FROM accounts")}
    assert len(hashes) == 2


def test_default_work_factor_is_stored_with_the_hash(tmp_path, monkeypatch):
    monkeypatch.undo()
    accounts = Accounts(tmp_path / "accounts.sqlite3")
    accounts.add(USER, PASSWORD)
    with accounts._db() as db:
        (stored,) = db.execute("SELECT password FROM accounts").fetchone()
    assert stored.startswith("scrypt$16384$8$5$")
    assert accounts.login(USER, PASSWORD) and accounts.login(USER, OTHER) is None


def test_raising_the_work_factor_keeps_existing_passwords(accounts, monkeypatch):
    monkeypatch.setattr(module, "SCRYPT", (2**5, 8, 2))
    assert accounts.login(USER, PASSWORD)


def test_password_matches_across_unicode_forms(accounts):
    assert accounts.login(USER, unicodedata.normalize("NFD", PASSWORD))


def test_username_ignores_case_and_outer_spaces(accounts):
    assert accounts.login(f" {USER.upper()} ", PASSWORD)


@pytest.mark.parametrize("username", ["ab", "a" * 33, "sinh viên", "a@b.example", ""])
def test_add_rejects_unsupported_usernames(accounts, username):
    with pytest.raises(ValueError, match="Username"):
        accounts.add(username, PASSWORD)


@pytest.mark.parametrize("password", ["x" * 11, "x" * 129])
def test_password_length_is_bounded(accounts, password):
    with pytest.raises(ValueError, match="Password"):
        accounts.add("student-02", password)
    with pytest.raises(ValueError, match="Password"):
        accounts.set_password(USER, password)


def test_add_keeps_an_existing_account(accounts):
    with pytest.raises(ValueError, match="exists"):
        accounts.add(USER, OTHER)
    assert accounts.login(USER, PASSWORD)


def test_reading_a_missing_file_does_not_create_it(tmp_path):
    empty = Accounts(tmp_path / "accounts.sqlite3")
    assert empty.login(USER, PASSWORD) is None
    assert empty.owner("0" * 64) is None and empty.ended({"0" * 64}) == {"0" * 64}
    assert empty.list() == []
    assert not empty.path.exists()


def test_login_started_before_a_password_reset_is_not_issued(accounts, monkeypatch):
    verify = module._matches

    def reset_after_check(password, stored):
        result = verify(password, stored)
        accounts.set_password(USER, OTHER)
        return result

    monkeypatch.setattr(module, "_matches", reset_after_check)
    assert accounts.login(USER, PASSWORD) is None


def test_login_opens_a_session(client):
    response = _login(client)
    assert response.status_code == 200
    assert response.json()["expires_in"] == LOGIN_SECONDS
    session = _start(client, _bearer(response))
    assert client.get("/v1/timeline", headers=session).status_code == 200


def test_wrong_password_unknown_and_disabled_accounts_look_the_same(client, accounts):
    accounts.add("student-02", PASSWORD)
    accounts.set_disabled("student-02", True)
    replies = [
        _login(client, password=OTHER),
        _login(client, username="nobody"),
        _login(client, username="student-02"),
    ]
    _refused(replies[0], 401, "invalid_credentials")
    assert len({reply.text for reply in replies}) == 1


@pytest.mark.parametrize("options", [{}, {"demo": True}, {"key": "k" * 20}])
def test_sessions_need_a_login_when_required(client, options):
    _refused(client.post("/v1/sessions", json=options), 401, "login_required")
    bad = {"Authorization": "Bearer invalid"}
    _refused(client.post("/v1/sessions", json=options, headers=bad), 401, "login_required")


def test_login_and_session_tokens_are_not_interchangeable(client):
    login = _bearer(_login(client))
    session = _start(client, login)
    _refused(client.get("/v1/timeline", headers=login), 401, "session_required")
    _refused(client.post("/v1/sessions", json={}, headers=session), 401, "login_required")
    _refused(client.post("/v1/auth/logout", headers=session), 401, "login_required")


def test_logout_ends_only_its_own_login_and_sessions(client):
    first, second = _bearer(_login(client)), _bearer(_login(client))
    ended, kept = _start(client, first), _start(client, second)
    assert client.post("/v1/auth/logout", headers=first).status_code == 204
    _refused(client.get("/v1/timeline", headers=ended), 401, "session_required")
    _refused(client.post("/v1/sessions", json={}, headers=first), 401, "login_required")
    _refused(client.post("/v1/auth/logout", headers=first), 401, "login_required")
    assert client.get("/v1/timeline", headers=kept).status_code == 200


@pytest.mark.parametrize(
    "revoke",
    [
        lambda accounts: accounts.set_password(USER, OTHER),
        lambda accounts: accounts.set_disabled(USER, True),
        lambda accounts: accounts.delete(USER),
    ],
    ids=["reset", "disable", "delete"],
)
def test_account_changes_end_logins_and_open_sessions(client, accounts, revoke):
    login = _bearer(_login(client))
    session = _start(client, login)
    revoke(Accounts(accounts.path, clock=accounts.clock))  # The CLI is another process.
    _refused(client.get("/v1/timeline", headers=session), 401, "login_required")
    _refused(client.post("/v1/sessions", json={}, headers=login), 401, "login_required")
    _refused(_login(client), 401, "invalid_credentials")


def test_enabling_restores_login_but_not_old_tokens(client, accounts):
    login = _bearer(_login(client))
    accounts.set_disabled(USER, True)
    accounts.set_disabled(USER, False)
    _refused(client.post("/v1/sessions", json={}, headers=login), 401, "login_required")
    assert _login(client).status_code == 200


def test_login_expires(client, clock):
    login = _bearer(_login(client))
    session = _start(client, login)
    clock.now += LOGIN_SECONDS
    _refused(client.get("/v1/timeline", headers=session), 401, "login_required")
    _refused(client.post("/v1/sessions", json={}, headers=login), 401, "login_required")


def test_repeated_failures_pause_one_username(client, accounts):
    accounts.add("student-02", PASSWORD)
    for _ in range(10):
        _refused(_login(client, password=OTHER), 401, "invalid_credentials")
    paused = _login(client)
    _refused(paused, 429, "too_many_attempts")
    assert int(paused.headers["Retry-After"]) > 0
    assert _login(client, username="student-02").status_code == 200


def test_random_usernames_pause_their_address_but_no_other(accounts, monkeypatch):
    monkeypatch.setattr(service, "ADDRESS_ATTEMPTS", 3)
    app = create_app(accounts=accounts, require_login=True)
    attacker = TestClient(app, client=("203.0.113.7", 5000))
    for number in range(3):
        _refused(_login(attacker, username=f"nobody-{number}"), 401, "invalid_credentials")
    paused = _login(attacker, username="nobody-3")
    _refused(paused, 429, "too_many_attempts")
    assert int(paused.headers["Retry-After"]) > 0
    assert _login(TestClient(app, client=("198.51.100.9", 5000))).status_code == 200


def test_a_paused_address_cannot_pause_more_usernames(accounts, monkeypatch):
    monkeypatch.setattr(service, "ADDRESS_ATTEMPTS", 1)
    app = create_app(accounts=accounts)
    attacker = TestClient(app, client=("203.0.113.7", 5000))
    for _ in range(12):
        _login(attacker, password=OTHER)
    assert _login(TestClient(app, client=("198.51.100.9", 5000))).status_code == 200


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
        (None, "unknown"),
    ],
)
def test_addresses_of_one_subscriber_share_a_key(host, key):
    assert client_key(host) == key


@pytest.fixture
def held_checks(monkeypatch):
    """Hold every password check until `release` is set; `started` counts the held ones."""
    started, release = Semaphore(0), Event()
    verify = module._matches

    def held(password, stored):
        started.release()
        assert release.wait(10)
        return verify(password, stored)

    monkeypatch.setattr(module, "_matches", held)
    yield started, release
    release.set()


def test_a_login_waits_for_a_free_password_check(client, held_checks):
    started, release = held_checks
    with ThreadPoolExecutor(service.MAX_PASSWORD_CHECKS + 1) as pool:
        for number in range(service.MAX_PASSWORD_CHECKS):
            pool.submit(_login, client, username=f"nobody-{number}")
        for _ in range(service.MAX_PASSWORD_CHECKS):
            assert started.acquire(timeout=10)
        waiting = pool.submit(_login, client)
        assert not started.acquire(timeout=0.2)  # The extra check must not start yet.
        assert not waiting.done()
        release.set()
        assert waiting.result(10).status_code == 200


def test_a_login_gives_up_when_no_password_check_ends(client, held_checks, monkeypatch):
    monkeypatch.setattr(service, "LOGIN_WAIT_SECONDS", 0.05)
    started, release = held_checks
    with ThreadPoolExecutor(service.MAX_PASSWORD_CHECKS) as pool:
        for number in range(service.MAX_PASSWORD_CHECKS):
            pool.submit(_login, client, username=f"nobody-{number}")
        for _ in range(service.MAX_PASSWORD_CHECKS):
            assert started.acquire(timeout=10)
        _refused(_login(client), 503, "busy")
        release.set()
    assert _login(client).status_code == 200


def test_ended_logins_free_their_sessions(client, accounts, monkeypatch):
    monkeypatch.setattr(service, "MAX_SESSIONS", 2)
    accounts.add("student-02", PASSWORD)
    first, second = _bearer(_login(client)), _bearer(_login(client, username="student-02"))
    ended = [_start(client, first) for _ in range(2)]
    _refused(client.post("/v1/sessions", json={}, headers=second), 503, "busy")
    accounts.set_disabled(USER, True)
    kept = _start(client, second)
    _refused(client.get("/v1/timeline", headers=ended[0]), 401, "session_required")
    _start(client, second)
    assert client.get("/v1/timeline", headers=kept).status_code == 200


def test_one_account_cannot_take_every_session(client, accounts, monkeypatch):
    monkeypatch.setattr(service, "MAX_ACCOUNT_SESSIONS", 2)
    accounts.add("student-02", PASSWORD)
    logins = [_bearer(_login(client)) for _ in range(2)]
    session = _start(client, logins[0])
    _start(client, logins[1])
    for login in logins:
        _refused(client.post("/v1/sessions", json={}, headers=login), 503, "busy")
    _start(client, _bearer(_login(client, username="student-02")))
    assert client.delete("/v1/session", headers=session).status_code == 204
    _start(client, logins[1])


def test_an_account_at_its_limit_can_replace_its_session(client, monkeypatch):
    monkeypatch.setattr(service, "MAX_ACCOUNT_SESSIONS", 1)
    login = _bearer(_login(client))
    old = client.post("/v1/sessions", json={}, headers=login)
    _refused(client.post("/v1/sessions", json={}, headers=login), 503, "busy")
    body = {"replaces": old.json()["token"]}
    new = client.post("/v1/sessions", json=body, headers=login)
    assert client.get("/v1/timeline", headers=_bearer(new)).status_code == 200
    _refused(client.get("/v1/timeline", headers=_bearer(old)), 401, "session_required")


def test_refused_logins_and_full_accounts_do_not_use_up_session_starts(accounts, monkeypatch):
    monkeypatch.setattr(service, "MAX_ACCOUNT_SESSIONS", 1)
    limit = ClientLimit(starts=2)
    with TestClient(create_app(accounts=accounts, require_login=True, clients=limit)) as api:
        login = _bearer(_login(api))
        session = _start(api, login)
        for _ in range(3):
            _refused(api.post("/v1/sessions", json={}), 401, "login_required")
            _refused(api.post("/v1/sessions", json={}, headers=login), 503, "busy")
        assert api.delete("/v1/session", headers=session).status_code == 204
        _start(api, login)


def test_open_sessions_without_login_have_no_account_limit(accounts, monkeypatch):
    monkeypatch.setattr(service, "MAX_ACCOUNT_SESSIONS", 1)
    with TestClient(create_app(accounts=accounts)) as api:
        for _ in range(3):
            assert api.post("/v1/sessions", json={}).status_code == 201


def test_an_unreadable_account_file_does_not_stop_the_cleanup(client, accounts, monkeypatch):
    session = _start(client, _bearer(_login(client)))

    def fail(logins):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(accounts, "ended", fail)
    _start(client, _bearer(_login(client)))
    assert client.get("/v1/timeline", headers=session).status_code == 200


def test_throttle_reopens_after_its_window_and_stays_bounded():
    clock = Clock()
    throttle = LoginThrottle(attempts=2, window=60, capacity=3, clock=clock)
    assert [throttle.wait("a") for _ in range(3)] == [0, 0, 60]
    clock.now += 60
    assert throttle.wait("a") == 0
    throttle.clear("a")
    assert [throttle.wait("a") for _ in range(2)] == [0, 0]
    for name in "bcdef":
        throttle.wait(name)
    assert len(throttle) == 3


def test_invalid_login_body_does_not_echo_the_password(client):
    response = client.post("/v1/auth/login", json={"username": USER, "password": [PASSWORD]})
    _refused(response, 422, "invalid_input")
    assert PASSWORD not in response.text


def test_calendar_and_health_stay_open_when_login_is_required(accounts, tmp_path):
    store = Store(tmp_path / "workspaces.sqlite3")
    with TestClient(create_app(accounts=accounts, require_login=True, store=store)) as api:
        session = _start(api, _bearer(_login(api)))
        path = api.post("/v1/calendar", headers=session).json()["path"]
        assert api.get(path).status_code == 200
        assert api.get("/health").status_code == 200


def test_login_is_optional_by_default(accounts):
    with TestClient(create_app(accounts=accounts)) as api:
        session = _bearer(api.post("/v1/sessions", json={"demo": True}))
        assert api.get("/v1/timeline", headers=session).status_code == 200
        assert _login(api).status_code == 200


def test_login_without_account_storage(accounts):
    with TestClient(create_app()) as api:
        _refused(_login(api), 503, "storage_unavailable")
    with pytest.raises(ValueError, match="accounts"):
        create_app(require_login=True)


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("0", False), ("1", True)])
def test_login_setting(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SMARTNOTICE_REQUIRE_LOGIN", raising=False)
    else:
        monkeypatch.setenv("SMARTNOTICE_REQUIRE_LOGIN", value)
    assert login_required_from_env() is expected


def test_unclear_login_setting_stops_startup(monkeypatch):
    monkeypatch.setenv("SMARTNOTICE_REQUIRE_LOGIN", "yess")
    with pytest.raises(ValueError, match="SMARTNOTICE_REQUIRE_LOGIN"):
        login_required_from_env()


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    create_key_file(tmp_path / "data.key")
    monkeypatch.setenv("SMARTNOTICE_DATA_KEY_FILE", str(tmp_path / "data.key"))
    monkeypatch.setenv("SMARTNOTICE_DATABASE", str(tmp_path / "cli.sqlite3"))

    def run(*args, password=None):
        if password is not None:
            monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
            args = (*args, "--password-stdin")
        main(["account", *args])
        return capsys.readouterr().out

    return run


def test_cli_manages_an_account(cli):
    accounts = Accounts.from_env()
    assert PASSWORD not in cli("add", USER, password=PASSWORD)
    assert accounts.login(USER, PASSWORD)
    cli("reset-password", USER, password=OTHER)
    assert accounts.login(USER, PASSWORD) is None and accounts.login(USER, OTHER)
    cli("disable", USER)
    assert accounts.login(USER, OTHER) is None
    (row,) = json.loads(cli("list"))
    assert row["username"] == USER and row["disabled"] is True
    assert re.match(r"\d{4}-\d\d-\d\dT", row["created"]) and set(row) == {
        "username",
        "created",
        "disabled",
        "data_keys",
    }
    cli("enable", USER)
    assert accounts.login(USER, OTHER)
    cli("delete", USER)
    assert json.loads(cli("list")) == []


@pytest.mark.parametrize("command", ["reset-password", "disable", "enable", "delete"])
def test_cli_reports_an_unknown_account(cli, capsys, command):
    password = PASSWORD if command == "reset-password" else None
    with pytest.raises(SystemExit) as stopped:
        cli(command, "nobody", password=password)
    assert stopped.value.code == 1
    assert "Unknown account" in capsys.readouterr().err


def test_cli_prompt_requires_matching_passwords(cli, monkeypatch, capsys):
    answers = iter([PASSWORD, OTHER, PASSWORD, PASSWORD])
    monkeypatch.setattr("getpass.getpass", lambda prompt: next(answers))
    with pytest.raises(SystemExit):
        cli("add", USER)
    assert "do not match" in capsys.readouterr().err
    cli("add", USER)
    assert Accounts.from_env().login(USER, PASSWORD)
