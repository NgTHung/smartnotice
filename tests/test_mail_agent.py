"""Verify the local mail agent with synthetic mail and a fake IMAP server."""

import imaplib
import json
import os
import ssl
import sys
import time
from base64 import b64encode
from dataclasses import replace
from datetime import date
from email import errors as email_errors
from email.header import Header
from hashlib import sha256
from string import ascii_lowercase
from threading import Event, Thread

import keyring.backends.fail
import keyring.backends.null
import pytest
from imap_server import FakeImap
from keyring.backend import KeyringBackend
from smartnotice.agent import cli as agent_cli
from smartnotice.agent import errors, messages
from smartnotice.agent import state as agent_state
from smartnotice.agent.delivery import ServiceRefused, deliver
from smartnotice.agent.errors import (
    AgentError,
    MailRejected,
    NotPaired,
    PassEnded,
    SourceUnavailable,
    Unpaired,
)
from smartnotice.agent.messages import MAX_RAW_BYTES, prepare_upload
from smartnotice.agent.secrets import SecretStore, system_backend
from smartnotice.agent.sources import FolderSource, GmailSource, connect_gmail, encode_label
from smartnotice.agent.state import AgentState
from smartnotice.app.contracts import AgentStatus, MailUpload
from smartnotice.cli import main

KEY = b"k" * 32
START = date(2026, 12, 1)
USER, PASSWORD = "student@example.invalid", "abcdefghijklmnop"


def mail(number=1, body="Nộp hồ sơ trước ngày 05/01/2027.", extra=""):
    return (
        f"Message-ID: <{number}@example.invalid>\r\n{extra}"
        "From: Phòng Đào tạo <office@example.invalid>\r\n"
        "To: Trần Thị Bích <20999999@student.hcmus.edu.vn>\r\n"
        "Subject: Private subject\r\n"
        "Date: Wed, 30 Dec 2026 08:00:00 +0700\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "Content-Transfer-Encoding: 8bit\r\n\r\n"
        f"{body}\r\n"
    ).encode()


# Uploads


@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf", b"\r\n", b"\xef\xbb\xbf\n \t\n"])
def test_upload_holds_redacted_text_and_no_header_or_attachment(prefix):
    raw = (
        prefix
        + (
            "Message-ID: <1@example.invalid>\r\n"
            "From: Phòng Đào tạo <office@example.invalid>\r\n"
            "To: Trần Thị Bích <20999999@student.hcmus.edu.vn>\r\n"
            "Subject: Private subject\r\nDate: Wed, 30 Dec 2026 08:00:00 +0700\r\n"
            'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b"\r\n\r\n'
            "--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
            "Chào Trần Thị Bích, MSSV 20999999. Nộp đơn trước 05/01/2027.\r\n"
            "--b\r\nContent-Type: text/plain; name=secret.txt\r\n"
            "Content-Disposition: attachment; filename=secret.txt\r\n\r\n"
            "Attached secret\r\n--b--\r\n"
        ).encode()
    )
    upload = prepare_upload(raw, KEY)
    sent = upload.model_dump_json()
    assert "Nộp đơn trước 05/01/2027." in upload.text
    assert upload.reference_date == date(2026, 12, 30)
    assert upload.redaction_count >= 2
    for private in ("Bích", "20999999", "office", "example.invalid", "subject", "secret"):
        assert private not in sent
    assert set(upload.model_dump()) == {
        "text",
        "redaction_count",
        "reference_date",
        "stream",
        "parser_warnings",
        "filter_version",
    }


@pytest.mark.parametrize(
    "raw",
    [
        b"Nop ho so. This file has no headers.",
        mail(body="Nop ho so.\n--mixed\nContent-Type: text/plain\n\nAttached secret\n--mixed--"),
        mail(body="MIME-Version: 1.0\nContent-Type: text/plain\n\nAttached secret"),
    ],
)
def test_upload_rejects_headerless_mail_or_a_retained_mime_envelope(raw):
    with pytest.raises(MailRejected, match="unreadable"):
        prepare_upload(raw, KEY)


def test_a_notice_can_mention_a_content_type_in_prose():
    raw = mail(body="Gõ Content-Type: text/plain vào phần trả lời.\nContent-Type: text/plain")
    assert prepare_upload(raw, KEY).text == (
        "Gõ Content-Type: text/plain vào phần trả lời.\nContent-Type: text/plain"
    )


def test_upload_preserves_the_mime_defect_code():
    raw = mail(body="Nộp hồ sơ.").replace(b"\r\n\r\n", b"\r\n", 1)
    upload = prepare_upload(raw, KEY)
    assert upload.text == "Nộp hồ sơ."
    assert upload.parser_warnings == ["mime_defect:MissingHeaderBodySeparatorDefect"]


def test_upload_accepts_every_standard_library_mime_defect_code():
    upload = prepare_upload(mail(), KEY).model_dump()
    for defect in vars(email_errors).values():
        if isinstance(defect, type) and issubclass(defect, email_errors.MessageDefect):
            warning = f"mime_defect:{defect.__name__}"
            assert MailUpload.model_validate(
                upload | {"parser_warnings": [warning]}
            ).parser_warnings == [warning]


def test_upload_preserves_a_broken_base64_padding_warning():
    raw = (
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\n" + b64encode(b"Nop ho so.").rstrip(b"=")
    )
    upload = prepare_upload(raw, KEY)
    assert upload.text == "Nop ho so."
    assert upload.parser_warnings == ["mime_defect:InvalidBase64PaddingDefect"]


def test_upload_keeps_only_the_first_twenty_warning_codes(monkeypatch):
    raw = mail()
    warnings = [f"warning_{letter}" for letter in ascii_lowercase]
    parsed = replace(messages.parse_email_details(raw), warnings=warnings)
    monkeypatch.setattr(messages, "parse_email_details", lambda raw, **options: parsed)
    assert prepare_upload(raw, KEY).parser_warnings == warnings[:20]


def test_a_name_known_only_from_the_header_is_masked():
    raw = mail(body="Hồ sơ của Khánh Vy đã được duyệt.").replace(
        "Trần Thị Bích".encode(), Header("Khánh Vy", "utf-8").encode().encode()
    )
    assert prepare_upload(raw, KEY).text == "Hồ sơ của [NAME] đã được duyệt."


def test_a_personal_greeting_and_password_are_masked():
    raw = mail(body="Hi Bích,\r\nMật khẩu đăng nhập: q7abc4x9").replace(
        "Trần Thị Bích".encode(), Header("Trần Thị Bích", "utf-8").encode().encode()
    )
    text = prepare_upload(raw, KEY).text
    assert "Bích" not in text and "q7abc4x9" not in text


def test_stream_follows_the_thread_and_needs_the_local_key():
    first = prepare_upload(mail(1), KEY).stream
    reply = mail(2, extra="In-Reply-To: <1@example.invalid>\r\n")
    assert prepare_upload(reply, KEY).stream == first
    assert prepare_upload(mail(2), KEY).stream != first
    assert prepare_upload(mail(1), b"x" * 32).stream != first


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"Message-ID: <a@example.invalid>\r\n\r\n", "unreadable"),
        (mail(body="từ " * 6000), "too_long"),
        (b"x" * (MAX_RAW_BYTES + 1), "too_large"),
    ],
    ids=["empty", "long", "large"],
)
def test_unusable_mail_has_a_code(raw, code):
    with pytest.raises(MailRejected) as caught:
        prepare_upload(raw, KEY)
    assert caught.value.code == code


# Folder


def folder(tmp_path, *bodies):
    path = tmp_path / "mail"
    path.mkdir()
    for index, raw in enumerate(bodies):
        file = path / f"{len(bodies) - index}.eml"
        file.write_bytes(raw)
        os.utime(file, (1_798_000_000 + index, 1_798_000_000 + index))
    return path


def test_folder_reads_oldest_first_and_skips_files_before_the_start(tmp_path):
    path = folder(tmp_path, mail(1), mail(2), mail(3))
    os.utime(path / "3.eml", (1_600_000_000, 1_600_000_000))
    (path / "note.txt").write_text("ignored")
    with FolderSource(path, START) as source:
        assert [item.read() for item in source.items()] == [mail(2), mail(3)]


def test_a_locked_file_is_tried_again(tmp_path, monkeypatch):
    path = folder(tmp_path, mail(1), mail(2))
    current, read = state(tmp_path), FolderSource._read

    def locked(file):
        if file.name == "2.eml":
            raise MailRejected("file_unavailable", final=False)
        return read(file)

    with FolderSource(path, START) as source:
        monkeypatch.setattr(source, "_read", locked)
        uploads = []
        with pytest.raises(SourceUnavailable, match=r"file_unavailable.*2\.eml"):
            deliver(source, current, KEY, uploads.append, lambda: None)
        assert uploads == [] and current.finished == set()
        monkeypatch.undo()
        assert deliver(source, current, KEY, uploads.append, lambda: None) == {"sent": 2}
        assert uploads == [prepare_upload(mail(n), KEY) for n in (1, 2)]


def test_a_missing_folder_is_reported(tmp_path):
    with pytest.raises(AgentError, match="folder"):
        FolderSource(tmp_path / "none", START).__enter__()


# Gmail


def gmail(server, label="SmartNotice", password=PASSWORD):
    return GmailSource(
        USER, password, label, START, connect=lambda: imaplib.IMAP4("127.0.0.1", server.port)
    )


def test_gmail_reads_one_label_oldest_first_without_changing_it():
    labels = {"SmartNotice": [(5, mail(5)), (9, mail(9))], "INBOX": [(1, mail(1))]}
    with FakeImap(labels) as server, gmail(server) as source:
        items = list(source.items())
        assert [item.read() for item in items] == [mail(5), mail(9)]
        assert len({item.key for item in items}) == 2
    assert 'EXAMINE "SmartNotice"' in server.commands
    assert "UID SEARCH SINCE 01-Dec-2026" in server.commands
    fetches = [c for c in server.commands if "BODY" in c]
    assert fetches and all("BODY.PEEK[]" in c for c in fetches)
    used = {c.split()[0] if not c.startswith("UID") else c.split()[1] for c in server.commands}
    assert used == {"CAPABILITY", "LOGIN", "EXAMINE", "SEARCH", "FETCH", "LOGOUT"}


def test_gmail_does_not_download_oversized_mail():
    with FakeImap({"SmartNotice": [(5, MAX_RAW_BYTES + 1)]}) as server, gmail(server) as source:
        with pytest.raises(MailRejected) as caught:
            next(iter(source.items())).read()
    assert caught.value.code == "too_large"
    assert not [c for c in server.commands if "BODY" in c]


UNSOLICITED = [
    b"* 2 FETCH (FLAGS (\\Seen))",
    b"* 2 FETCH (UID 9 FLAGS (\\Seen))",
    b"* 1 FETCH (UID 5 FLAGS (\\Seen))",
    b"* 2 FETCH (UID 55 RFC822.SIZE 99999999)",
    b"* 2 FETCH (UID 9 BODY[] {5}\r\nother)",
]


@pytest.mark.parametrize("step", ["SIZE", "BODY"])
@pytest.mark.parametrize("line", UNSOLICITED)
def test_gmail_ignores_unsolicited_answers(step, line):
    with FakeImap({"SmartNotice": [(5, mail(5))]}) as server, gmail(server) as source:
        server.unsolicited[step] = [line]
        assert next(iter(source.items())).read() == mail(5)


def test_gmail_accepts_the_uid_after_the_body():
    with FakeImap({"SmartNotice": [(5, mail(5))]}) as server, gmail(server) as source:
        server.uid_after_body = True
        assert next(iter(source.items())).read() == mail(5)


@pytest.mark.parametrize("extra", [[], UNSOLICITED])
def test_a_message_without_an_answer_is_tried_again(tmp_path, extra):
    current, sent = state(tmp_path), []
    messages = [(5, mail(5)), (6, mail(6))]
    with FakeImap({"SmartNotice": messages}) as server:
        server.vanished.add(5)
        server.unsolicited["SIZE"] = extra
        with gmail(server) as source, pytest.raises(SourceUnavailable, match="gone"):
            deliver(source, current, KEY, sent.append, lambda: None)
        assert not sent and not current.finished
        messages.pop(0)
        with gmail(server) as source:
            assert deliver(source, current, KEY, sent.append, lambda: None) == {"sent": 1}
        assert sent == [prepare_upload(mail(6), KEY)]


def test_gmail_login_errors_hide_the_server_text_and_password():
    with FakeImap({"SmartNotice": []}) as server:
        with pytest.raises(AgentError) as caught:
            gmail(server, password="wrong").__enter__()
    assert "app password" in str(caught.value)
    assert "Invalid credentials" not in str(caught.value)
    assert not isinstance(caught.value, errors.SourceUnavailable)
    assert "wrong" not in repr(gmail(server, password="wrong"))


def test_gmail_reports_a_missing_label_and_a_lost_connection():
    with FakeImap({"INBOX": []}) as server:
        with pytest.raises(AgentError, match="label") as caught:
            gmail(server).__enter__()
        assert not isinstance(caught.value, errors.SourceUnavailable)
    with pytest.raises(AgentError, match="reach"):
        gmail(server).__enter__()


@pytest.mark.parametrize("command", ["LOGIN", "EXAMINE"])
@pytest.mark.parametrize("code", ["unavailable", "Throttled", "INUSE", "SERVERBUG", "LIMIT"])
def test_gmail_retries_temporary_login_and_label_refusals(command, code):
    with FakeImap({"SmartNotice": []}) as server:
        server.refusals[command] = f"NO [{code}] Private server detail for {USER}".encode()
        with pytest.raises(errors.SourceUnavailable) as caught:
            with gmail(server):
                pytest.fail("The server refused the connection")
    assert str(caught.value) == "Gmail is busy. Try again later"


@pytest.mark.parametrize(
    ("label", "encoded"),
    [
        ("SmartNotice", '"SmartNotice"'),
        ("R&D", '"R&-D"'),
        ("Trường", '"Tr&AbAe3Q-ng"'),
        ('a"b\\c', '"a\\"b\\\\c"'),
        ("台北", '"&U,BTFw-"'),
    ],
)
def test_labels_use_imap_utf7(label, encoded):
    assert encode_label(label) == encoded


def test_labels_cannot_inject_commands():
    with pytest.raises(AgentError):
        encode_label("a\r\nx DELETE b")


def test_gmail_connection_verifies_the_certificate(monkeypatch):
    seen = {}
    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda host, **options: seen.update(options, h=host))
    connect_gmail()
    assert seen["h"] == "imap.gmail.com"
    assert seen["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    assert seen["ssl_context"].check_hostname
    assert seen["timeout"]


# State and delivery


def state(tmp_path, connector="folder", target="mail"):
    return AgentState(connector=connector, target=target, since=START)


def test_state_round_trips_without_message_content(tmp_path):
    path = tmp_path / "private" / "agent.json"
    saved = state(tmp_path)
    saved.finished.add("abc")
    saved.save(path, create=True)
    assert AgentState.load(path) == saved
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {
        "connector",
        "target",
        "since",
        "finished",
        "confirmed",
        "connection_id",
    }
    path.write_text("{", encoding="utf-8")
    with pytest.raises(AgentError):
        AgentState.load(path)


def test_a_state_without_confirmation_loads(tmp_path):
    path = tmp_path / "agent.json"
    path.write_text(
        '{"connector":"folder","target":"mail","since":"2026-12-01","finished":["abc"]}',
        encoding="utf-8",
    )
    saved = AgentState.load(path)
    assert saved.confirmed is None and saved.finished == {"abc"}


def test_delivery_continues_past_rejected_mail_and_does_not_repeat_it(tmp_path):
    path = folder(tmp_path, mail(1), b"\r\n", mail(2), mail(3))
    current, saves, texts = state(tmp_path), [], []

    def send(upload):
        texts.append(upload)
        if len(texts) == 2:
            raise ServiceRefused("no_events")

    def run():
        with FolderSource(path, START) as source:
            return deliver(source, current, KEY, send, lambda: saves.append(len(current.finished)))

    assert run() == {"sent": 2, "unreadable": 1, "no_events": 1}
    assert saves == [1, 2, 3, 4]
    assert run() == {}
    assert len(texts) == 3


@pytest.mark.parametrize("header", ["Cc: a@[1.2.3", "To: a@[ ", "Cc: :;x"])
def test_a_malformed_address_header_does_not_stop_later_mail(tmp_path, header):
    path = folder(tmp_path, mail(1, extra=header + "\r\n"), mail(2))
    with FolderSource(path, START) as source:
        outcomes = deliver(source, state(tmp_path), KEY, lambda _: None, lambda: None)
    assert outcomes == {"unreadable": 1, "sent": 1}


@pytest.mark.parametrize("value", ["<a@[1.2.3", "<a@[ "])
def test_a_malformed_message_id_only_loses_the_thread(tmp_path, value):
    broken = f"Message-ID: {value}\r\n\r\nTask".encode()
    path = folder(tmp_path, broken, mail(2))
    uploads = []
    with FolderSource(path, START) as source:
        outcomes = deliver(source, state(tmp_path), KEY, uploads.append, lambda: None)
    assert outcomes == {"sent": 2}
    assert uploads[0].text == "Task"
    assert "malformed_message_id" in uploads[0].parser_warnings
    assert uploads[0].stream != uploads[1].stream


def test_delivery_stops_when_the_service_fails_and_repeats_that_message(tmp_path):
    path = folder(tmp_path, mail(1), mail(2))
    current, streams = state(tmp_path), []

    def send(upload):
        streams.append(upload.stream)
        if len(streams) == 1:
            raise ConnectionError

    with FolderSource(path, START) as source:
        with pytest.raises(ConnectionError):
            deliver(source, current, KEY, send, lambda: None)
        assert not current.finished
        assert deliver(source, current, KEY, send, lambda: None) == {"sent": 2}
    assert streams[0] == streams[1] != streams[2]


def test_a_changed_file_is_delivered_again(tmp_path):
    path = folder(tmp_path, mail(1)[:-10])
    current = state(tmp_path)
    with FolderSource(path, START) as source:
        deliver(source, current, KEY, lambda _: None, lambda: None)
        (path / "1.eml").write_bytes(mail(1))
        assert deliver(source, current, KEY, lambda _: None, lambda: None) == {"sent": 1}


# Secrets


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[service, username] = password

    def delete_password(self, service, username):
        del self.values[service, username]


def test_the_stream_key_is_random_and_stable():
    store = SecretStore(MemoryKeyring())
    assert store.stream_key() == store.stream_key()
    assert len(store.stream_key()) == 32
    assert store.stream_key() != SecretStore(MemoryKeyring()).stream_key()


@pytest.mark.parametrize("module", [keyring.backends.fail, keyring.backends.null])
def test_the_agent_refuses_stores_outside_the_operating_system(module):
    with pytest.raises(AgentError, match="credential store"):
        system_backend(module.Keyring())
    with pytest.raises(AgentError, match="credential store"):
        system_backend(MemoryKeyring())


# Commands


@pytest.fixture
def agent(tmp_path, monkeypatch):
    backend = MemoryKeyring()
    monkeypatch.setattr(agent_cli, "open_store", lambda: SecretStore(backend))
    path = tmp_path / "state" / "agent.json"
    monkeypatch.setattr(agent_state, "default_path", lambda: tmp_path / "locks" / "agent.json")

    def run(*args):
        main(["agent", "--state", str(path), *args])

    run.path, run.backend = path, backend
    return run


def test_folder_can_be_connected_previewed_and_disconnected(agent, tmp_path, capsys):
    path = folder(tmp_path, mail(1, body="Chào Trần Thị Bích. Nộp đơn."), b"\r\n")
    agent("connect", "folder", str(path))
    capsys.readouterr()
    agent("preview")
    shown = capsys.readouterr().out
    assert "Nộp đơn." in shown and "unreadable" in shown
    assert "Bích" not in shown and "Private subject" not in shown
    assert not AgentState.load(agent.path).finished
    agent("status")
    assert "folder" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        agent("connect", "folder", str(path))
    agent("disconnect")
    assert not agent.path.exists()
    with pytest.raises(SystemExit):
        agent("preview")


def test_gmail_credentials_stay_in_the_credential_store(agent, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: USER)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: "abcd efgh ijkl mnop")
    with FakeImap({"SmartNotice": [(5, mail())]}) as server:
        monkeypatch.setattr(
            "smartnotice.agent.sources.connect_gmail",
            lambda: imaplib.IMAP4("127.0.0.1", server.port),
        )
        agent("connect", "gmail", "--label", "SmartNotice")
        agent("preview")
        agent("status")
    shown = capsys.readouterr().out + agent.path.read_text(encoding="utf-8")
    assert "Nộp hồ sơ" in shown
    assert USER not in shown and "abcd" not in shown
    assert any(PASSWORD in value for value in agent.backend.values.values())
    agent("disconnect")
    assert not any(PASSWORD in value for value in agent.backend.values.values())


def test_older_gmail_is_explained_and_can_be_included(agent, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: USER)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: PASSWORD)
    with FakeImap({"SmartNotice": [(5, mail())]}) as server:
        server.arrived[5] = date(2020, 10, 22)
        monkeypatch.setattr(
            "smartnotice.agent.sources.connect_gmail",
            lambda: imaplib.IMAP4("127.0.0.1", server.port),
        )
        agent("connect", "gmail")
        capsys.readouterr()
        agent("preview")
        shown = capsys.readouterr().out
        assert "0 waiting" in shown and "1 older" in shown and "agent since" in shown
        agent("since", "2020-10-01")
        capsys.readouterr()
        agent("preview")
        shown = capsys.readouterr().out
        assert "Nộp hồ sơ" in shown and "older" not in shown


def test_older_files_are_explained_and_can_be_included(agent, tmp_path, capsys):
    path = folder(tmp_path, mail(1))
    os.utime(path / "1.eml", (1_600_000_000, 1_600_000_000))
    agent("connect", "folder", str(path))
    agent("preview")
    assert "1 older" in capsys.readouterr().out
    agent("since", "2020-09-01")
    agent("preview")
    assert "Nộp hồ sơ" in capsys.readouterr().out


def test_changing_the_start_keeps_finished_messages(agent, tmp_path):
    agent("connect", "folder", str(folder(tmp_path, mail(1))))
    saved = AgentState.load(agent.path)
    saved.finished.add("abc")
    saved.save(agent.path)
    agent("since", "2026-10-01")
    changed = AgentState.load(agent.path)
    assert changed.since == date(2026, 10, 1) and changed.finished == {"abc"}
    with pytest.raises(SystemExit):
        agent("since", "01/10/2026")


@pytest.mark.parametrize(
    ("address", "password", "message"),
    [
        (USER, "abcdefghijklmnố", "16"),
        (USER, "my own password", "16"),
        ("bích@example.invalid", PASSWORD, "email address"),
    ],
)
def test_gmail_credentials_are_checked_before_the_login(
    agent, monkeypatch, capsys, address, password, message
):
    def connect():
        raise AssertionError("The agent opened a connection")

    monkeypatch.setattr("builtins.input", lambda _: address)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: password)
    monkeypatch.setattr("smartnotice.agent.sources.connect_gmail", connect)
    with pytest.raises(SystemExit):
        agent("connect", "gmail")
    shown = capsys.readouterr().err
    assert message in shown and password not in shown and "ố" not in shown
    assert not agent.path.exists() and not agent.backend.values


def test_a_failed_gmail_login_saves_nothing(agent, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: USER)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: "z" * 16)
    with FakeImap({"SmartNotice": []}) as server:
        monkeypatch.setattr(
            "smartnotice.agent.sources.connect_gmail",
            lambda: imaplib.IMAP4("127.0.0.1", server.port),
        )
        with pytest.raises(SystemExit):
            agent("connect", "gmail")
    assert not agent.path.exists() and not agent.backend.values


# Confirmed delivery


TRACKER = "https://tracker.example.invalid"


class FakeService:
    def __init__(self):
        self.sent = []
        self.failures = []
        self.checks = 0
        self.status_failures = []
        self.deletes_on = None
        self.pairings = 0

    def pair(self, code, name):
        self.pairings += 1
        return f"fake-token-{self.pairings}"

    def status(self):
        self.checks += 1
        if self.status_failures and (failure := self.status_failures.pop(0)) is not None:
            raise failure
        return AgentStatus(name="Test computer", deletes_on=self.deletes_on)

    def send(self, upload):
        self.sent.append(upload)
        if self.failures and (failure := self.failures.pop(0)) is not None:
            raise failure


@pytest.fixture
def fake(monkeypatch):
    terminal = agent_cli._has_terminal
    monkeypatch.setattr(agent_cli, "_has_terminal", lambda: True)
    service = FakeService()
    service.has_terminal = terminal
    monkeypatch.setattr(agent_cli, "open_service", lambda url, token="": service)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: "abcd-efgh")
    return service


@pytest.fixture
def answers(monkeypatch):
    def install(*replies):
        pending = iter(replies)
        prompts = []

        def reply(prompt):
            prompts.append(prompt)
            assert prompt == "Type yes to send: "
            return next(pending)

        monkeypatch.setattr("builtins.input", reply)
        return prompts

    return install


def connect_and_pair(agent, tmp_path, *bodies):
    location = folder(tmp_path, *bodies)
    agent("connect", "folder", str(location))
    agent("since", START.isoformat())
    agent("pair", TRACKER, "--name", "Test computer")
    return location


def test_mail_is_sent_only_after_confirmation(agent, fake, tmp_path, answers, capsys):
    location = connect_and_pair(agent, tmp_path, mail(1, body="Chào Trần Thị Bích. Nộp đơn."))
    capsys.readouterr()
    answers("no")
    with pytest.raises(SystemExit) as caught:
        agent("run", "--once")
    shown = capsys.readouterr()
    assert caught.value.code == 1
    assert not fake.sent and not fake.checks
    assert AgentState.load(agent.path).confirmed is None
    assert "Nộp đơn." in shown.out and "Bích" not in shown.out
    assert (
        f"Redacted mail from {location} and later messages there will go to {TRACKER}. "
        "A computer of the SmartNotice team reads the text. "
        "If it cannot answer, Hugging Face reads it. "
        "Nothing is used for research or training."
    ) in shown.out
    prompts = answers("yes")
    agent("run", "--once")
    agent("run", "--once")
    assert len(prompts) == len(fake.sent) == 1
    address, token = SecretStore(agent.backend).service()
    state = AgentState.load(agent.path)
    assert (
        state.confirmed == sha256(f"{address}\0{token}\0{state.connection_id}".encode()).hexdigest()
    )


@pytest.mark.parametrize("change", ["folder", "pairing"])
def test_a_new_folder_or_pairing_asks_again(agent, fake, tmp_path, answers, change):
    location = connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    agent("run", "--once")
    if change == "folder":
        agent("disconnect")
        another = tmp_path / "another"
        another.mkdir()
        agent("connect", "folder", str(folder(another, mail(2))))
        agent("since", START.isoformat())
    else:
        agent("pair", TRACKER, "--name", "Test computer")
        incoming = location / "new.eml"
        incoming.write_bytes(mail(2))
        os.utime(incoming, (1_798_000_001, 1_798_000_001))
    prompts = answers("no")
    with pytest.raises(SystemExit) as caught:
        agent("run", "--once")
    assert caught.value.code == 1
    assert len(prompts) == len(fake.sent) == 1


@pytest.mark.parametrize("reply", ["", "YES", "yes "])
def test_only_yes_confirms(agent, fake, tmp_path, answers, capsys, reply):
    connect_and_pair(agent, tmp_path, mail(1))
    answers(reply)
    with pytest.raises(SystemExit) as caught:
        agent("run", "--once")
    assert caught.value.code == 1
    assert not fake.sent and "Nothing was sent" in capsys.readouterr().err


def test_without_a_keyboard_nothing_is_sent(agent, fake, tmp_path, monkeypatch, capsys):
    connect_and_pair(agent, tmp_path, mail(1))

    def no_keyboard(_):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_keyboard)
    with pytest.raises(SystemExit) as caught:
        agent("run", "--once")
    assert caught.value.code == 1
    assert not fake.sent and "Nothing was sent" in capsys.readouterr().err


def test_an_outage_keeps_the_order(agent, fake, tmp_path, answers, capsys):
    connect_and_pair(agent, tmp_path, mail(1), mail(2), mail(3))
    answers("yes")
    fake.failures = [None, PassEnded("busy", date(2026, 12, 30))]
    agent("run", "--once")
    (summary,) = [line for line in capsys.readouterr().out.splitlines() if "busy" in line]
    assert "2026-12-30" in summary and "1 sent" in summary
    agent("run", "--once")
    first, second, again, third = [upload.stream for upload in fake.sent]
    assert second == again and len({first, second, third}) == 3


def test_a_lost_mail_server_does_not_stop_the_agent(
    agent, fake, tmp_path, answers, monkeypatch, capsys
):
    connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    waits = []
    items = FolderSource.items
    listings = 0

    def listing(source):
        nonlocal listings
        listings += 1
        if listings == 1:
            raise errors.SourceUnavailable("The connection to Gmail was lost. Try again later")
        return items(source)

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(FolderSource, "items", listing)
    monkeypatch.setattr(time, "sleep", sleep)
    agent("run")
    assert len(fake.sent) == 1 and waits == [300, 300]
    shown = capsys.readouterr()
    assert "The connection to Gmail was lost. Try again later" in shown.out
    assert not shown.err


def test_full_workspace_tells_the_student_to_remove_tasks(agent, fake, tmp_path, answers, capsys):
    connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    fake.failures = [PassEnded("session_full", date(2026, 12, 30))]
    agent("run", "--once")
    shown = capsys.readouterr().out
    assert "session_full" in shown and "Remove tasks" in shown and "2026-12-30" in shown
    assert not AgentState.load(agent.path).finished


@pytest.mark.parametrize("step", ["status", "send"])
def test_an_unpaired_agent_stops_and_deletes_the_pairing(
    agent, fake, tmp_path, answers, monkeypatch, capsys, step
):
    connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    failures = fake.status_failures if step == "status" else fake.failures
    failures.append(Unpaired("Pair this computer again with smartnotice agent pair"))
    monkeypatch.setattr(time, "sleep", lambda _: pytest.fail("An unpaired agent must stop"))
    with pytest.raises(SystemExit) as caught:
        agent("run")
    assert caught.value.code == 1
    assert "agent pair" in capsys.readouterr().err
    with pytest.raises(NotPaired):
        SecretStore(agent.backend).service()
    assert fake.checks == 1 and len(fake.sent) == (step == "send")


def test_run_reports_the_deletion_date_without_printing_mail(
    agent, fake, tmp_path, answers, capsys
):
    location = connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    agent("run", "--once")
    capsys.readouterr()
    file = location / "new.eml"
    file.write_bytes(mail(2, body="Nội dung riêng tư của thư."))
    os.utime(file, (1_798_000_001, 1_798_000_001))
    fake.deletes_on = date(2027, 1, 25)
    agent("run", "--once")
    shown = capsys.readouterr()
    assert "2027-01-25" in shown.out and "1 sent" in shown.out
    for private in ("Nội dung riêng tư", "Private subject", "student.hcmus.edu.vn", "fake-token"):
        assert private not in shown.out + shown.err
    assert len(fake.sent) == 2 and fake.sent[-1].text == "Nội dung riêng tư của thư."


def test_running_agent_deduplicates_repeated_failures_and_reloads_the_start(
    agent, fake, tmp_path, answers, monkeypatch, capsys
):
    location = connect_and_pair(agent, tmp_path, mail(1), mail(2))
    os.utime(location / "2.eml", (1_600_000_000, 1_600_000_000))
    answers("yes")
    fake.status_failures = [PassEnded("unavailable"), PassEnded("unavailable")]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            agent("since", "2020-09-01")
        if len(waits) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", sleep)
    agent("run")
    shown = capsys.readouterr()
    assert shown.out.count("unavailable") == 1 and "2 sent" in shown.out
    assert not shown.err
    assert waits == [300, 300, 300] and fake.checks == 3 and len(fake.sent) == 2


def test_agent_keeps_a_start_date_changed_during_an_upload(
    agent, fake, tmp_path, answers, monkeypatch
):
    connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    send = fake.send

    def change_date(upload):
        send(upload)
        agent("since", "2020-09-01")

    monkeypatch.setattr(fake, "send", change_date)
    agent("run", "--once")
    saved = AgentState.load(agent.path)
    assert saved.since == date(2020, 9, 1) and len(saved.finished) == 1


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("connect", "Could not reach Gmail"),
        ("lost", "The connection to Gmail was lost"),
        ("refused", "Gmail refused to list or read the label"),
    ],
)
def test_gmail_uses_a_retryable_error_for_outages(failure, message):
    class UnavailableImap:
        def login(self, address, password):
            pass

        def select(self, mailbox, readonly):
            return "OK", [b"0"]

        def logout(self):
            pass

        def response(self, code):
            return code, [b"1"]

        def uid(self, *command):
            if failure == "lost":
                raise imaplib.IMAP4.abort(USER)
            return "NO", [USER.encode()]

    def connect():
        if failure == "connect":
            raise OSError(USER)
        return UnavailableImap()

    with pytest.raises(errors.SourceUnavailable, match=message) as caught:
        with GmailSource(USER, PASSWORD, "SmartNotice", START, connect=connect) as source:
            list(source.items())
    assert "Try again later" in str(caught.value) and USER not in str(caught.value)


@pytest.mark.parametrize(
    ("action", "error"), [("pair", "The pairing changed"), ("disconnect", "No mail is connected")]
)
def test_agent_stops_when_the_connection_changes_between_messages(
    agent, fake, tmp_path, answers, monkeypatch, capsys, action, error
):
    connect_and_pair(agent, tmp_path, mail(1), mail(2))
    answers("yes")
    read = FolderSource._read

    def change_connection(path):
        if len(fake.sent) == 1:
            assert len(AgentState.load(agent.path).finished) == 1
            if action == "pair":
                agent("pair", TRACKER, "--name", "Second pairing")
            else:
                agent("disconnect")
        return read(path)

    monkeypatch.setattr(FolderSource, "_read", staticmethod(change_connection))
    with pytest.raises(SystemExit) as caught:
        agent("run", "--once")
    assert caught.value.code == 1 and len(fake.sent) == 1
    assert error in capsys.readouterr().err
    assert agent.path.exists() == (action == "pair")


NO_READABLE_MAIL = "No readable mail is waiting. The agent asks for confirmation when mail arrives."


@pytest.mark.parametrize("contents", ["empty", "unreadable", "finished"])
def test_run_without_readable_mail_exits_without_prompt(
    agent, fake, tmp_path, answers, capsys, contents
):
    bodies = {"empty": (), "unreadable": (b"\r\n",), "finished": (mail(1),)}
    connect_and_pair(agent, tmp_path, *bodies[contents])
    if contents == "finished":
        answers("yes")
        agent("run", "--once")
        agent("pair", TRACKER, "--name", "Second pairing")
        fake.sent.clear()
    capsys.readouterr()
    prompts = answers()
    agent("run", "--once")
    shown = capsys.readouterr()
    assert shown.out.count(NO_READABLE_MAIL) == 1
    assert not prompts and not fake.sent and not shown.err


@pytest.mark.parametrize("arrival", [1, 2])
def test_agent_previews_new_mail_and_then_asks_for_confirmation(
    agent, fake, tmp_path, monkeypatch, capsys, arrival
):
    location = connect_and_pair(agent, tmp_path)
    waits = []

    def confirm(prompt):
        assert prompt == "Type yes to send: "
        shown = capsys.readouterr().out
        assert shown.count(NO_READABLE_MAIL) == 1
        assert "Nộp đơn mới." in shown and not fake.sent
        return "yes"

    def wait(seconds):
        waits.append(seconds)
        if len(waits) == arrival:
            path = location / "arrived.eml"
            path.write_bytes(mail(body="Nộp đơn mới."))
            os.utime(path, (1_798_000_000, 1_798_000_000))
        if len(waits) == arrival + 1:
            raise KeyboardInterrupt

    capsys.readouterr()
    monkeypatch.setattr("builtins.input", confirm)
    monkeypatch.setattr(time, "sleep", wait)
    agent("run")
    assert waits == [300] * (arrival + 1) and len(fake.sent) == 1


def test_confirmation_finds_readable_mail_after_the_default_preview_limit(
    agent, fake, tmp_path, monkeypatch, capsys
):
    connect_and_pair(agent, tmp_path, *([b"\r\n"] * 11), mail(body="Nộp đơn mới."))
    agent("preview", "--limit", "11")
    assert "Nộp đơn mới." not in capsys.readouterr().out

    def confirm(prompt):
        assert prompt == "Type yes to send: "
        assert "Nộp đơn mới." in capsys.readouterr().out
        assert not fake.sent
        return "yes"

    monkeypatch.setattr("builtins.input", confirm)
    agent("run", "--once")
    assert len(fake.sent) == 1


@pytest.mark.parametrize("tty_in, tty_out", [(False, True), (True, False), (False, False)])
def test_first_run_requires_both_terminal_streams(
    agent, fake, tmp_path, monkeypatch, capsys, tty_in, tty_out
):
    connect_and_pair(agent, tmp_path, b"\r\n", mail(body="Private synthetic body."))
    capsys.readouterr()
    monkeypatch.setattr(agent_cli, "_has_terminal", fake.has_terminal)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty_in)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty_out)
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    with pytest.raises(SystemExit):
        agent("run", "--once")
    shown = capsys.readouterr()
    assert "agent run" in shown.err and "terminal" in shown.err
    assert "Private synthetic body." not in shown.out + shown.err
    assert "1 unreadable" in shown.out and not fake.sent
    agent("preview")
    assert "Private synthetic body." in capsys.readouterr().out
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    agent("run", "--once")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("Already confirmed"))
    agent("run", "--once")
    assert len(fake.sent) == 1


def test_confirmation_remembers_rejections_without_a_preview(
    agent, fake, tmp_path, answers, capsys
):
    connect_and_pair(agent, tmp_path, b"\r\n", b"")
    answers()
    capsys.readouterr()
    agent("run", "--once")
    assert "2 unreadable" in capsys.readouterr().out
    assert len(AgentState.load(agent.path).finished) == 2
    agent("run", "--once")
    assert "unreadable" not in capsys.readouterr().out and not fake.sent


def test_gmail_connection_cannot_inherit_confirmation_or_delete_other_credentials(
    agent, fake, tmp_path, monkeypatch, capsys
):
    first = folder(tmp_path, mail(1))
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    second = folder(second_dir, mail(2))
    other_state = second_dir / "agent.json"
    other_address = "other@example.invalid"
    current_address = USER

    def gmail_source(address, password, label, since):
        return FolderSource(first if address == USER else second, START)

    def reply(prompt):
        return "yes" if prompt == "Type yes to send: " else current_address

    def other(*args):
        main(["agent", "--state", str(other_state), *args])

    monkeypatch.setattr(agent_cli, "GmailSource", gmail_source)
    monkeypatch.setattr(agent_cli.getpass, "getpass", lambda _: PASSWORD)
    monkeypatch.setattr("builtins.input", reply)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    agent("connect", "gmail")
    agent("pair", TRACKER)
    agent("run", "--once")
    assert len(fake.sent) == 1
    current_address = other_address
    other("connect", "gmail")
    capsys.readouterr()
    for command in (("run", "--once"), ("preview",)):
        with pytest.raises(SystemExit):
            agent(*command)
        result = capsys.readouterr()
        assert "Disconnect and connect" in result.err and "Nộp hồ sơ" not in result.out
    assert len(fake.sent) == 1
    agent("disconnect")
    other("preview")
    assert "Nộp hồ sơ" in capsys.readouterr().out


@pytest.mark.parametrize("saved_id", [None, "other"])
def test_legacy_state_requires_reconnect_and_only_deletes_legacy_mailbox(
    agent, monkeypatch, capsys, saved_id
):
    agent.path.parent.mkdir()
    agent.path.write_text('{"connector":"gmail","target":"SmartNotice","since":"2026-12-01"}')
    credential = {"address": USER, "password": PASSWORD}
    if saved_id is not None:
        credential["connection_id"] = saved_id
    agent.backend.set_password("smartnotice-agent", "mailbox", json.dumps(credential))
    monkeypatch.setattr(
        agent_cli, "GmailSource", lambda *args: pytest.fail("Legacy credential used")
    )
    with pytest.raises(SystemExit):
        agent("preview")
    assert "Disconnect and connect" in capsys.readouterr().err
    agent("disconnect")
    assert not agent.path.exists()
    assert bool(agent.backend.get_password("smartnotice-agent", "mailbox")) == bool(saved_id)


def test_disconnect_serializes_with_finished_save(agent, tmp_path, monkeypatch):
    agent("connect", "folder", str(folder(tmp_path, mail(1))))
    state = AgentState.load(agent.path)
    state.finished.add("done")
    entered, resume, disconnected = Event(), Event(), Event()
    save = AgentState.save

    def pause(current, path, **options):
        entered.set()
        assert resume.wait(5)
        save(current, path, **options)

    def disconnect():
        agent("disconnect")
        disconnected.set()

    monkeypatch.setattr(AgentState, "save", pause)
    store = SecretStore(agent.backend)
    saving = Thread(target=agent_cli._save_finished, args=(agent.path, state, store))
    saving.start()
    removing = Thread(target=disconnect)
    try:
        assert entered.wait(5)
        removing.start()
        assert not disconnected.wait(0.3)
    finally:
        resume.set()
        saving.join(5)
        if removing.ident is not None:
            removing.join(5)
    assert disconnected.is_set() and not agent.path.exists()
    with pytest.raises(AgentError, match="No mail is connected"):
        agent_cli._save_finished(agent.path, state, store)
    assert not agent.path.exists()


def test_disconnect_reports_damaged_state_and_keeps_unidentified_credentials(agent, capsys):
    agent.path.parent.mkdir()
    agent.path.write_text("{", encoding="utf-8")
    store = SecretStore(agent.backend)
    store.save_mailbox(USER, PASSWORD, "other")
    agent("disconnect")
    assert "The damaged state could not identify a mailbox credential." in capsys.readouterr().out
    assert not agent.path.exists()
    assert store.mailbox("other") == (USER, PASSWORD)


def test_disconnect_during_an_upload_does_not_restore_state(
    agent, fake, tmp_path, answers, monkeypatch
):
    connect_and_pair(agent, tmp_path, mail(1))
    answers("yes")
    original = fake.send

    def send(upload):
        agent("disconnect")
        original(upload)

    monkeypatch.setattr(fake, "send", send)
    with pytest.raises(SystemExit):
        agent("run", "--once")
    assert len(fake.sent) == 1 and not agent.path.exists()
