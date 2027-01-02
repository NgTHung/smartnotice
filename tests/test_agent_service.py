"""Exercise the agent service client without a network or system credential store."""

import json
from datetime import date

import httpx
import pytest
from keyring.errors import KeyringError
from smartnotice.agent import cli as agent_cli
from smartnotice.agent.delivery import ServiceRefused
from smartnotice.agent.errors import AgentError, PassEnded, Unpaired
from smartnotice.agent.secrets import SecretStore
from smartnotice.agent.service import Service, check_address
from smartnotice.app.contracts import AgentStatus, MailUpload
from test_mail_agent import agent as agent

ADDRESS = "https://tracker.example.invalid"
TOKEN = "invented-bearer-token"
PRIVATE = "Invented private text: student@example.invalid"


@pytest.fixture
def upload():
    return MailUpload(
        text="Nộp hồ sơ trước ngày 05/01/2027.",
        reference_date=date(2026, 12, 30),
        redaction_count=1,
        stream="example",
        parser_warnings=[],
        filter_version=3,
    )


def answering(requests, status, body, *, url=ADDRESS, token=TOKEN, headers=None):
    def answer(request):
        requests.append(request)
        if isinstance(body, dict):
            return httpx.Response(status, json=body, headers=headers)
        return httpx.Response(status, text=body, headers=headers)

    return Service(url, token, transport=httpx.MockTransport(answer))


@pytest.mark.parametrize(
    "url",
    [
        "https://tracker.example.invalid/",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://[::1]:8000",
    ],
)
def test_safe_addresses_are_accepted(url):
    assert check_address(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://tracker.example.invalid",
        "http://localhost.example.invalid",
        "ftp://127.0.0.1",
        "https://user:pw@tracker.example.invalid",
        "https://tracker.example.invalid/app",
        "https://tracker.example.invalid?x=1",
        "https://tracker.example.invalid:0",
        "tracker",
        "https://tracker.example.invalid#",
        "https://tracker.example.invalid?",
        "https://tracker.example.invalid:65536",
        "https://tracker.example.invalid\n",
        "http://[::1]other.invalid",
    ],
)
def test_other_addresses_are_refused(url):
    with pytest.raises(AgentError):
        check_address(url)


def test_a_request_holds_only_the_upload(upload):
    requests = []
    answering(requests, 200, {"changed": 1}).send(upload)
    (request,) = requests
    assert request.method == "POST" and request.url == f"{ADDRESS}/v1/agent/notices"
    assert json.loads(request.content) == upload.model_dump(mode="json")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.extensions["timeout"]["connect"] == 10
    assert request.extensions["timeout"]["read"] == 300


@pytest.mark.parametrize(
    "code", ["no_events", "invalid_input", "model_invalid_output", "conflict", "too_large"]
)
def test_rejected_mail_is_finished(upload, code):
    with pytest.raises(ServiceRefused) as caught:
        answering([], 422, {"code": code, "detail": "x"}).send(upload)
    assert caught.value.code == code


@pytest.mark.parametrize(
    "status,body,code",
    [
        (503, {"code": "busy"}, "busy"),
        (503, {"code": "model_unavailable"}, "model_unavailable"),
        (429, {"code": "rate_limited"}, "rate_limited"),
        (409, {"code": "session_full"}, "session_full"),
        (500, {"code": "a_later_code"}, "a_later_code"),
        (502, "<html>", "unavailable"),
        (200, "<html>Log in</html>", "unavailable"),
        (200, {"ok": True}, "unavailable"),
        (307, "", "unavailable"),
    ],
)
def test_other_failures_end_the_pass(upload, status, body, code):
    requests = []
    headers = {"Location": "https://elsewhere.example.invalid/login"} if status == 307 else None
    with pytest.raises(PassEnded) as caught:
        answering(requests, status, body, headers=headers).send(upload)
    assert (caught.value.code, caught.value.reference_date) == (code, upload.reference_date)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "code,text", [("agent_outdated", "Update"), ("terms_outdated", "dashboard")]
)
def test_some_answers_stop_the_agent(upload, code, text):
    with pytest.raises(AgentError, match=text):
        answering([], 409, {"code": code}).send(upload)


@pytest.mark.parametrize("code", ["agent_revoked", "workspace_required"])
def test_a_revoked_computer_must_pair_again(upload, code):
    with pytest.raises(Unpaired, match="agent pair"):
        answering([], 401, {"code": code}).send(upload)


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
def test_network_failures_end_the_pass_without_their_text(upload, error):
    def fail(request):
        raise error(f"{PRIVATE} {TOKEN}", request=request)

    service = Service(ADDRESS, TOKEN, transport=httpx.MockTransport(fail))
    with pytest.raises(PassEnded, match="^unavailable$") as caught:
        service.send(upload)
    assert caught.value.reference_date == upload.reference_date


@pytest.mark.parametrize(
    ("code", "shown"),
    [
        ("busy", "busy"),
        (PRIVATE, "unavailable"),
        ("busy\n", "unavailable"),
        ("a" * 41, "unavailable"),
    ],
)
def test_only_safe_server_codes_are_shown(upload, code, shown):
    with pytest.raises(PassEnded, match=f"^{shown}$") as caught:
        answering([], 503, {"code": code, "detail": f"{PRIVATE} {TOKEN}"}).send(upload)
    assert caught.value.code == shown


def install_answer(monkeypatch, status, body):
    requests = []

    def open_service(url, token=""):
        return answering(requests, status, body, url=url, token=token)

    monkeypatch.setattr(agent_cli, "open_service", open_service)
    return requests


def test_pair_saves_only_in_the_credential_store(agent, monkeypatch, capsys):
    requests = install_answer(monkeypatch, 201, {"token": TOKEN})
    prompts = []

    def code(prompt):
        prompts.append(prompt)
        return "abcd-efgh"

    monkeypatch.setattr(agent_cli.getpass, "getpass", code)
    agent("pair", f"{ADDRESS}/", "--name", "School Laptop")
    (request,) = requests
    assert request.method == "POST" and request.url == f"{ADDRESS}/v1/agents"
    assert json.loads(request.content) == {"code": "abcd-efgh", "name": "School Laptop"}
    assert "Authorization" not in request.headers
    assert len(prompts) == 1 and "code" in prompts[0].lower()
    assert SecretStore(agent.backend).service() == (ADDRESS, TOKEN)
    assert len(agent.backend.values) == 1 and not agent.path.exists()
    shown = capsys.readouterr()
    assert "School Laptop" in shown.out
    assert TOKEN not in shown.out + shown.err and "abcd-efgh" not in shown.out + shown.err


@pytest.mark.parametrize(("hostname", "name"), [("x" * 45, "x" * 40), ("", "Computer")])
def test_pair_defaults_to_the_computer_hostname(agent, monkeypatch, capsys, hostname, name):
    requests = install_answer(monkeypatch, 201, {"token": TOKEN})
    monkeypatch.setattr(agent_cli.socket, "gethostname", lambda: hostname)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: "abcd-efgh")
    agent("pair", ADDRESS)
    (request,) = requests
    assert json.loads(request.content)["name"] == name
    assert name in capsys.readouterr().out


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, {"code": "invalid_credentials", "detail": PRIVATE}, "The code is wrong or expired"),
        (429, {"code": "too_many_attempts", "detail": PRIVATE}, "Too many attempts"),
        (200, {"unexpected": TOKEN}, "unavailable"),
        pytest.param(201, {"token": ""}, "unavailable", id="empty_token"),
    ],
)
def test_failed_pairing_saves_nothing(agent, monkeypatch, capsys, status, body, message):
    install_answer(monkeypatch, status, body)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: "abcd-efgh")
    with pytest.raises(SystemExit):
        agent("pair", ADDRESS, "--name", "School Laptop")
    shown = capsys.readouterr().err
    assert message in shown and PRIVATE not in shown and TOKEN not in shown
    assert not agent.backend.values and not agent.path.exists()


def test_pair_checks_the_address_before_prompting(agent, monkeypatch):
    def unexpected(*_):
        pytest.fail("Pairing prompted for a code or opened the service")

    monkeypatch.setattr(agent_cli.getpass, "getpass", unexpected)
    monkeypatch.setattr(agent_cli, "open_service", unexpected)
    with pytest.raises(SystemExit):
        agent("pair", "http://tracker.example.invalid")


@pytest.mark.parametrize("name", ["", "x" * 41, "Laptop\x1b"])
def test_pair_refuses_invalid_computer_names(name):
    requests = []
    with pytest.raises(AgentError):
        answering(requests, 201, {"token": TOKEN}).pair("abcd-efgh", name)
    assert not requests


def test_status_returns_the_service_record():
    requests = []
    status = answering(requests, 200, {"name": "School Laptop", "deletes_on": None}).status()
    (request,) = requests
    assert request.method == "GET" and request.url == f"{ADDRESS}/v1/agent/status"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert status == AgentStatus(name="School Laptop", deletes_on=None)


def test_status_without_pairing_makes_no_request(agent, monkeypatch, capsys):
    def unexpected(*_):
        pytest.fail("Status opened the service without a pairing")

    monkeypatch.setattr(agent_cli, "open_service", unexpected)
    agent("status")
    assert "agent pair" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("locked", "The credential store is locked or unavailable"),
        ("damaged", "The service pairing is damaged"),
    ],
)
def test_status_fails_when_the_pairing_cannot_be_read(agent, monkeypatch, capsys, problem, message):
    store = SecretStore(agent.backend)
    store.save_service(ADDRESS, TOKEN)
    requests = install_answer(monkeypatch, 200, {"name": "School Laptop", "deletes_on": None})
    if problem == "locked":

        def locked(*_):
            raise KeyringError(PRIVATE)

        monkeypatch.setattr(agent.backend, "get_password", locked)
    else:
        (key,) = agent.backend.values
        agent.backend.values[key] = PRIVATE
    with pytest.raises(SystemExit) as caught:
        agent("status")
    assert caught.value.code == 1
    shown = capsys.readouterr()
    assert message in shown.err and PRIVATE not in shown.err + shown.out
    assert not requests


def test_status_shows_the_service_address_and_deletion_date(agent, monkeypatch, capsys):
    SecretStore(agent.backend).save_service(ADDRESS, TOKEN)
    requests = install_answer(
        monkeypatch, 200, {"name": "School Laptop", "deletes_on": "2027-01-25"}
    )
    agent("status")
    shown = capsys.readouterr()
    assert ADDRESS in shown.out and "Service connected." in shown.out
    assert "2027-01-25" in shown.out
    assert TOKEN not in shown.out + shown.err
    assert len(requests) == 1


@pytest.mark.parametrize("code", ["agent_revoked", "workspace_required"])
def test_status_deletes_a_revoked_pairing(agent, monkeypatch, capsys, code):
    store = SecretStore(agent.backend)
    store.save_service(ADDRESS, TOKEN)
    store.save_mailbox("student@example.invalid", "invented-app-password", "local-connection")
    install_answer(monkeypatch, 401, {"code": code, "detail": PRIVATE})
    with pytest.raises(SystemExit):
        agent("status")
    shown = capsys.readouterr()
    assert ADDRESS in shown.out and "agent pair" in shown.err
    assert PRIVATE not in shown.out + shown.err and TOKEN not in shown.out + shown.err
    with pytest.raises(AgentError, match="agent pair"):
        store.service()
    assert store.mailbox("local-connection") == ("student@example.invalid", "invented-app-password")


def test_unavailable_status_keeps_the_pairing(agent, monkeypatch, capsys):
    store = SecretStore(agent.backend)
    store.save_service(ADDRESS, TOKEN)
    install_answer(monkeypatch, 200, f"<html>{PRIVATE} {TOKEN}</html>")
    with pytest.raises(SystemExit):
        agent("status")
    shown = capsys.readouterr()
    assert ADDRESS in shown.out and "unavailable" in shown.err
    assert PRIVATE not in shown.out + shown.err and TOKEN not in shown.out + shown.err
    assert store.service() == (ADDRESS, TOKEN)
