"""Check encrypted, account-owned storage with invented credentials and text."""

import json
import os
import re
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from smartnotice.app import accounts as module
from smartnotice.app import vault as vault_module
from smartnotice.app.accounts import Accounts
from smartnotice.app.agents import Agents, AgentsFull
from smartnotice.app.api import create_app
from smartnotice.app.database import RETENTION_SECONDS, SCHEMA_VERSION, connect, open_from_env
from smartnotice.app.vault import DecryptionError, Vault, create_key_file, key_id
from smartnotice.app.workspaces import AccountWorkspaces
from smartnotice.cli import main

ANN, BINH = "student-01", "student-02"
PASSWORD = "mật khẩu thử nghiệm"
STATE, OTHER_STATE = '{"events":["Nộp hồ sơ học bổng"]}', '{"events":["Đóng học phí"]}'
TOKEN, OTHER_TOKEN = "a" * 32, "b" * 32
DAY = 24 * 3600


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def cheap_hashes(monkeypatch):
    monkeypatch.setattr(module, "SCRYPT", (2**4, 8, 1))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "keys" / "data.key"
    create_key_file(path)
    return path


@pytest.fixture
def path(tmp_path):
    return tmp_path / "smartnotice.sqlite3"


@pytest.fixture
def accounts(path, clock):
    return Accounts(path, clock=clock)


@pytest.fixture
def workspaces(path, key_file, clock):
    return AccountWorkspaces(path, Vault.read(key_file), clock=clock)


def identify(accounts, username):
    """Return the ID that a login of this account resolves to."""
    return accounts.owner(module.token_hash(accounts.login(username, PASSWORD)))


@pytest.fixture
def owners(accounts, workspaces):
    """Give two accounts a workspace with a calendar."""
    result = []
    for name, state, token in ((ANN, STATE, TOKEN), (BINH, OTHER_STATE, OTHER_TOKEN)):
        accounts.add(name, PASSWORD)
        owner = identify(accounts, name)
        workspaces.create(owner, state, 1)
        assert workspaces.set_calendar(owner, token)
        result.append(owner)
    return result


@pytest.fixture
def agents(path, clock, owners):
    return Agents(path, clock=clock)


def new_code(agents, account):
    with connect(agents.path) as db:
        (login,) = db.execute(
            "SELECT token_hash FROM logins WHERE account_id = ?", (account,)
        ).fetchone()
    return agents.new_code(account, login)


def rows(path, table):
    with connect(path) as db:
        return db.execute(f"SELECT * FROM {table}").fetchall()


def test_each_account_reads_only_its_own_workspace(workspaces, owners):
    ann, binh = owners
    assert (workspaces.load(ann), workspaces.calendar(ann)) == (STATE, TOKEN)
    assert (workspaces.load(binh), workspaces.calendar(binh)) == (OTHER_STATE, OTHER_TOKEN)
    assert workspaces.by_calendar(TOKEN) == STATE
    assert workspaces.by_calendar(OTHER_TOKEN) == OTHER_STATE


def test_changes_of_one_account_leave_the_other_untouched(path, workspaces, owners):
    ann, binh = owners
    before = [row for row in rows(path, "workspaces") if row[0] == binh]
    assert workspaces.save(ann, '{"events":[]}')
    assert workspaces.set_calendar(ann, "c" * 32)
    workspaces.delete(ann)
    assert [row for row in rows(path, "workspaces")] == before
    assert workspaces.load(ann) is None and workspaces.by_calendar("c" * 32) is None


@pytest.mark.parametrize("name", ["", "%", ANN, "0" * 32, "' OR 1=1 --"])
def test_an_unknown_id_reaches_no_workspace(path, workspaces, owners, name):
    before = rows(path, "workspaces")
    assert workspaces.load(name) is None and workspaces.calendar(name) is None
    assert not workspaces.save(name, "{}") and not workspaces.set_calendar(name, "d" * 32)
    workspaces.delete(name)
    with pytest.raises(ValueError):
        workspaces.create(name, "{}", 1)
    assert rows(path, "workspaces") == before


def test_two_accounts_cannot_share_a_calendar_token(workspaces, owners):
    with pytest.raises(Exception, match="UNIQUE"):
        workspaces.set_calendar(owners[1], TOKEN)
    assert workspaces.by_calendar(TOKEN) == STATE


def test_a_second_workspace_does_not_replace_the_first(workspaces, owners):
    with pytest.raises(ValueError):
        workspaces.create(owners[0], "{}", 2)
    assert workspaces.load(owners[0]) == STATE


def test_a_new_calendar_token_disables_the_old_one(workspaces, owners):
    assert workspaces.set_calendar(owners[0], "c" * 32)
    assert workspaces.by_calendar(TOKEN) is None and workspaces.by_calendar("c" * 32) == STATE
    assert workspaces.set_calendar(owners[0], None)
    assert workspaces.calendar(owners[0]) is None and workspaces.by_calendar("c" * 32) is None


def test_deleting_an_account_removes_every_private_row(path, accounts, workspaces, owners, agents):
    ann, binh = owners
    for account in owners:
        assert agents.pair(new_code(agents, account), "Laptop")
        new_code(agents, account)
    accounts.delete(ANN)
    with connect(path) as db:
        tables = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        assert set(tables) == {"accounts", "agents", "logins", "pairing_codes", "workspaces"}
        for table in tables:
            found = db.execute(f"SELECT * FROM {table}").fetchall()
            assert found and not any(ann in row for row in found)
    assert workspaces.by_calendar(TOKEN) is None and workspaces.load(binh) == OTHER_STATE


def test_a_code_pairs_one_computer_once(path, agents, owners):
    code = new_code(agents, owners[0])
    assert re.fullmatch("[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}", code)
    (account, code_hash, _) = rows(path, "pairing_codes")[0]
    assert account == owners[0]
    assert code_hash == module.token_hash(code.replace("-", ""))
    token = agents.pair(" " + code.lower().replace("-", " "), "Laptop")
    assert agents.owner(token)[1:] == (owners[0], "Laptop")
    assert agents.pair(code, "Laptop") is None
    assert rows(path, "agents")[0][2] == module.token_hash(token)
    stored = str(rows(path, "agents") + rows(path, "pairing_codes"))
    assert token not in stored and code not in stored


def test_codes_expire_and_replace_each_other(agents, owners, clock):
    first, second = new_code(agents, owners[0]), new_code(agents, owners[0])
    assert agents.pair(first, "Laptop") is None
    clock.now += 600
    assert agents.pair(second, "Laptop") is None


def test_an_account_pairs_five_computers(agents, owners):
    for number in range(5):
        agents.pair(new_code(agents, owners[0]), f"PC {number}")
    with pytest.raises(AgentsFull):
        new_code(agents, owners[0])
    assert new_code(agents, owners[1])
    paired = agents.list(owners[0])
    assert [agent["name"] for agent in paired] == [f"PC {number}" for number in range(5)]
    assert agents.revoke(owners[0], paired[0]["id"])
    assert new_code(agents, owners[0])


def test_an_account_cannot_revoke_the_computer_of_another(agents, owners):
    token = agents.pair(new_code(agents, owners[0]), "Laptop")
    assert not agents.revoke(owners[1], agents.owner(token).id)
    assert agents.list(owners[1]) == [] and agents.owner(token)


@pytest.mark.parametrize(
    "event", ["revoke", "workspace", "password", "disable", "delete", "expiry"]
)
def test_a_token_ends_with_its_pairing(agents, accounts, workspaces, owners, clock, event):
    token, code = agents.pair(new_code(agents, owners[0]), "Laptop"), new_code(agents, owners[0])
    other = agents.pair(new_code(agents, owners[1]), "Desktop")
    if event == "expiry":
        clock.now += 180 * 24 * 3600
    else:
        {
            "revoke": lambda: agents.revoke(owners[0], agents.owner(token).id),
            "workspace": lambda: workspaces.delete(owners[0]),
            "password": lambda: accounts.set_password(ANN, PASSWORD),
            "disable": lambda: accounts.set_disabled(ANN, True),
            "delete": lambda: accounts.delete(ANN),
        }[event]()
        assert agents.owner(other)
    assert agents.owner(token) is None
    if event not in ("revoke", "expiry"):
        assert agents.pair(code, "Laptop") is None


def test_uploads_do_not_extend_the_workspace(agents, workspaces, owners, clock):
    end = workspaces.ends(owners[0])
    token = agents.pair(new_code(agents, owners[0]), "Laptop")
    agent = agents.owner(token)
    assert agents.list(owners[0]) == [
        {"id": agent.id, "name": "Laptop", "paired": clock.now, "last_upload": None}
    ]
    clock.now += 60
    agents.uploaded(agent.id)
    assert agents.list(owners[0])[0]["last_upload"] == clock.now
    assert workspaces.ends(owners[0]) == end


def test_accepting_terms_updates_the_version_and_the_workspace_end(workspaces, owners, clock):
    account = owners[0]
    assert workspaces.terms(account) == 1
    assert workspaces.ends(account) == clock.now + RETENTION_SECONDS
    clock.now += DAY
    workspaces.accept_terms(account, 2)
    assert workspaces.terms(account) == 2
    assert workspaces.load(account) == STATE
    assert workspaces.ends(account) == clock.now + RETENTION_SECONDS


@pytest.mark.parametrize("version", [1, 2])
def test_an_older_database_gains_the_agent_tables(
    path, accounts, workspaces, owners, clock, version
):
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE agents")
        db.execute("DROP TABLE pairing_codes")
        if version == 1:
            db.execute("ALTER TABLE accounts DROP COLUMN expires")
        db.execute(f"PRAGMA user_version = {version}")
    db.close()
    agents = Agents(path, clock=clock)
    assert agents.owner(agents.pair(new_code(agents, owners[0]), "Laptop"))
    assert workspaces.load(owners[0]) == STATE
    accounts.add("student-03", PASSWORD, lifetime=60)


def test_a_reused_username_inherits_nothing(accounts, workspaces, owners):
    accounts.delete(ANN)
    accounts.add(ANN, PASSWORD)
    again = identify(accounts, ANN)
    assert again != owners[0] and workspaces.load(again) is None


def test_a_password_reset_or_disabled_account_keeps_the_workspace(accounts, workspaces, owners):
    accounts.set_password(ANN, "another invented phrase")
    accounts.set_disabled(ANN, True)
    assert workspaces.load(owners[0]) == STATE


def test_a_disabled_account_has_no_readable_calendar(accounts, workspaces, owners):
    accounts.set_disabled(ANN, True)
    assert workspaces.by_calendar(TOKEN) is None
    assert workspaces.by_calendar(OTHER_TOKEN) == OTHER_STATE
    accounts.set_disabled(ANN, False)
    assert workspaces.by_calendar(TOKEN) == STATE


def test_a_running_service_deletes_expired_rows_without_a_login(
    path, accounts, workspaces, owners, clock
):
    with TestClient(create_app(accounts=accounts, workspaces=workspaces)) as client:
        clock.now += RETENTION_SECONDS
        # Opening a demo runs the same cleanup as the periodic task.
        assert client.post("/v1/demo", json={}).status_code == 201
    assert rows(path, "workspaces") == rows(path, "logins") == []
    assert len(rows(path, "accounts")) == 2


def test_the_file_holds_no_private_text_or_token(path, workspaces, owners, key_file):
    raw = path.read_bytes()
    for secret in ("học bổng", "Đóng học phí", "events", TOKEN, OTHER_TOKEN, PASSWORD):
        assert secret.encode() not in raw
    assert key_file.read_bytes().split(b":")[1].strip() not in raw


def test_deleted_values_leave_the_file(path, workspaces, owners):
    with connect(path) as db:
        query = "SELECT state FROM workspaces WHERE account_id = ?"
        (sealed,) = db.execute(query, (owners[0],)).fetchone()
    assert sealed in path.read_bytes()
    workspaces.delete(owners[0])
    assert sealed not in path.read_bytes()


@pytest.mark.parametrize("column", ["state", "calendar"])
def test_a_value_moved_to_another_account_does_not_open(path, workspaces, owners, column):
    ann, binh = owners
    with connect(path) as db:
        db.execute(
            f"UPDATE workspaces SET {column} ="
            f" (SELECT {column} FROM workspaces WHERE account_id = ?) WHERE account_id = ?",
            (ann, binh),
        )
    read = workspaces.load if column == "state" else workspaces.calendar
    assert read(ann) in (STATE, TOKEN)
    with pytest.raises(DecryptionError):
        read(binh)


def test_a_value_moved_to_another_column_does_not_open(path, workspaces, owners):
    with connect(path) as db:
        db.execute("UPDATE workspaces SET state = calendar")
    with pytest.raises(DecryptionError):
        workspaces.load(owners[0])


def test_a_workspace_ends_180_days_after_the_last_login(accounts, workspaces, owners, clock):
    clock.now += 100 * DAY
    accounts.login(ANN, PASSWORD)
    assert workspaces.ends(owners[0]) == clock.now + RETENTION_SECONDS
    clock.now += RETENTION_SECONDS - 100 * DAY
    assert workspaces.load(owners[1]) is None and workspaces.by_calendar(OTHER_TOKEN) is None
    assert workspaces.load(owners[0]) == STATE
    # Reading the calendar and saving are not logins.
    workspaces.by_calendar(TOKEN)
    workspaces.save(owners[0], STATE)
    clock.now += 100 * DAY
    assert workspaces.load(owners[0]) is None
    assert {row["username"] for row in accounts.list()} == {ANN, BINH}


def test_a_late_login_does_not_revive_an_expired_workspace(accounts, workspaces, owners, clock):
    clock.now += RETENTION_SECONDS
    assert identify(accounts, ANN) == owners[0]
    assert workspaces.load(owners[0]) is None


def test_a_failed_login_does_not_extend_the_workspace(accounts, workspaces, owners, clock):
    clock.now += RETENTION_SECONDS - DAY
    assert accounts.login(ANN, "a wrong invented phrase") is None
    clock.now += DAY
    assert workspaces.load(owners[0]) is None


def test_sealing_twice_gives_different_values(key_file):
    vault = Vault.read(key_file)
    first, second = vault.seal(STATE, "row"), vault.seal(STATE, "row")
    assert first != second and vault.open(first, "row") == vault.open(second, "row") == STATE


@pytest.mark.parametrize("position", [0, 10, -1])
def test_a_changed_byte_is_detected(key_file, position):
    vault = Vault.read(key_file)
    sealed = bytearray(vault.seal(STATE, "row"))
    sealed[position] ^= 1
    with pytest.raises(DecryptionError):
        vault.open(bytes(sealed), "row")
    with pytest.raises(DecryptionError):
        vault.open(b"", "row")


def test_a_new_first_key_keeps_older_values_readable(tmp_path, key_file):
    old = Vault.read(key_file).seal(STATE, "row")
    create_key_file(tmp_path / "new.key")
    rotated = tmp_path / "rotated.key"
    rotated.write_text((tmp_path / "new.key").read_text() + key_file.read_text())
    vault = Vault.read(rotated)
    assert vault.open(old, "row") == STATE
    fresh = vault.seal(STATE, "row")
    assert key_id(fresh) != key_id(old)
    assert Vault.read(tmp_path / "new.key").open(fresh, "row") == STATE


@pytest.mark.parametrize(
    "content",
    ["", "secret", "0a0a0a0a:c2hvcnQ=", "0a0a0a0a:" + "A" * 43 + "=\nsecret", "học"],
)
def test_an_invalid_key_file_is_refused_without_quoting_it(tmp_path, content):
    path = tmp_path / "bad.key"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="data key file") as error:
        Vault.read(path)
    assert not content or content not in str(error.value)


def test_a_repeated_key_id_is_refused(tmp_path, key_file):
    path = tmp_path / "twice.key"
    path.write_text(key_file.read_text() * 2)
    with pytest.raises(ValueError, match="repeats"):
        Vault.read(path)


def test_a_wrong_key_under_a_known_id_is_refused(tmp_path, key_file):
    create_key_file(tmp_path / "other.key")
    name = key_file.read_text().split(":")[0]
    mixed = tmp_path / "mixed.key"
    mixed.write_text(name + ":" + (tmp_path / "other.key").read_text().split(":")[1])
    with pytest.raises(ValueError, match="does not match its ID"):
        Vault.read(mixed)


def test_an_existing_key_file_is_never_replaced(key_file):
    before = key_file.read_bytes()
    with pytest.raises(FileExistsError):
        create_key_file(key_file)
    assert key_file.read_bytes() == before


def test_a_failed_write_leaves_no_key_file(monkeypatch, tmp_path):
    path = tmp_path / "data.key"

    def full_disk(*args, **options):
        file = os.fdopen(*args, **options)

        def write(text):
            raise OSError(28, "No space left on device")

        file.write = write
        return file

    with monkeypatch.context() as patch:
        patch.setattr(vault_module, "os", type("Os", (), vars(os) | {"fdopen": full_disk}))
        with pytest.raises(OSError, match="No space"):
            create_key_file(path)
    assert not path.exists()
    create_key_file(path)
    Vault.read(path)


def test_a_new_key_is_on_disk_before_the_command_reports_success(monkeypatch, tmp_path):
    path, synced = tmp_path / "data.key", []
    fake = type("Os", (), vars(os) | {"fsync": lambda _: synced.append(path.read_bytes())})
    with monkeypatch.context() as patch:
        patch.setattr(vault_module, "os", fake)
        create_key_file(path)
    assert synced == [path.read_bytes()]


@pytest.mark.skipif(os.name == "nt", reason="Windows does not use POSIX modes")
def test_only_the_owner_can_read_the_key_and_the_database(path, key_file, owners):
    assert {file.stat().st_mode & 0o777 for file in (path, key_file)} == {0o600}


@pytest.fixture
def settings(monkeypatch, path):
    monkeypatch.setenv("SMARTNOTICE_DATABASE", str(path))
    for name in ("SMARTNOTICE_DATA_KEY_FILE", "SMARTNOTICE_ACCOUNTS", "SMARTNOTICE_STORE"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_without_a_key_there_are_no_accounts_and_no_file(settings, path):
    assert open_from_env() is None and Accounts.from_env() is None
    assert not path.exists()


def test_a_missing_setting_cannot_hide_stored_accounts(settings, owners):
    with pytest.raises(ValueError, match="SMARTNOTICE_DATA_KEY_FILE"):
        open_from_env()


@pytest.mark.parametrize("present", [False, True])
def test_an_unusable_key_file_is_an_error(settings, tmp_path, present):
    key = tmp_path / "wrong.key"
    if present:
        key.write_text("wrong")
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(key))
    with pytest.raises(ValueError, match="SMARTNOTICE_DATA_KEY_FILE"):
        open_from_env()


@pytest.mark.usefixtures("owners")
def test_the_key_must_match_the_database(settings, tmp_path, path, key_file, clock):
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(key_file))
    assert open_from_env(clock=clock)[0] == path
    create_key_file(tmp_path / "other.key")
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(tmp_path / "other.key"))
    with pytest.raises(ValueError, match="lacks a key"):
        open_from_env(clock=clock)
    # Expired workspaces no longer need their key.
    clock.now += RETENTION_SECONDS
    assert open_from_env(clock=clock)[0] == path
    assert rows(path, "workspaces") == []


def test_expired_workspaces_are_deleted_even_when_the_key_check_fails(
    settings, tmp_path, path, accounts, owners, clock
):
    clock.now += RETENTION_SECONDS - DAY
    accounts.login(BINH, PASSWORD)
    clock.now += DAY  # Only the other workspace has expired.
    create_key_file(tmp_path / "other.key")
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(tmp_path / "other.key"))
    with pytest.raises(ValueError, match="lacks a key"):
        open_from_env(clock=clock)
    with connect(path) as db:
        assert db.execute("SELECT account_id FROM workspaces").fetchall() == [(owners[1],)]


@pytest.mark.usefixtures("owners")
def test_a_missing_key_is_named(settings, tmp_path, path, key_file, clock):
    other = tmp_path / "other.key"
    create_key_file(other)
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(other))
    with pytest.raises(ValueError) as caught:
        open_from_env(clock=clock)
    used, held = (file.read_text(encoding="ascii")[:8] for file in (key_file, other))
    assert used in str(caught.value) and held not in str(caught.value)


def test_a_key_file_can_start_with_a_byte_order_mark(key_file):
    sealed = Vault.read(key_file).seal(STATE, "state")
    key_file.write_bytes(b"\xef\xbb\xbf" + key_file.read_bytes())
    assert Vault.read(key_file).open(sealed, "state") == STATE


def test_a_key_file_in_another_encoding_is_explained(key_file):
    key_file.write_text(key_file.read_text(encoding="ascii"), encoding="utf-16")
    with pytest.raises(ValueError, match="UTF-8"):
        Vault.read(key_file)


def test_the_old_accounts_setting_is_reported_as_ignored(settings, tmp_path, caplog):
    assert open_from_env() is None and not caplog.records
    settings.setenv("SMARTNOTICE_ACCOUNTS", str(tmp_path / "accounts.sqlite3"))
    assert open_from_env() is None
    assert "SMARTNOTICE_ACCOUNTS" in caplog.text and str(tmp_path) not in caplog.text


@pytest.mark.parametrize("spelling", ["same", "indirect", "link"])
@pytest.mark.parametrize("exists", [False, True])
def test_the_database_and_the_store_cannot_be_one_file(settings, path, spelling, exists):
    if exists or spelling == "link":
        path.touch()
    other = path
    if spelling == "indirect":
        other = path.parent / "folder" / ".." / path.name
    elif spelling == "link":
        other = path.with_name("link.sqlite3")
        os.link(path, other)
    settings.setenv("SMARTNOTICE_STORE", str(other))
    for opened in (open_from_env, Accounts.without_key):
        with pytest.raises(ValueError, match="SMARTNOTICE_DATABASE and SMARTNOTICE_STORE"):
            opened()


def test_an_old_accounts_file_beside_the_database_is_reported(settings, path, caplog):
    path.with_name("accounts.sqlite3").touch()
    assert open_from_env() is None
    assert "accounts.sqlite3" in caplog.text and "password" in caplog.text


def test_the_list_shows_which_accounts_use_a_key(tmp_path, path, accounts, owners, key_file):
    other = tmp_path / "other.key"
    create_key_file(other)
    used, new = (file.read_text(encoding="ascii")[:8] for file in (key_file, other))
    accounts.add("student-03", PASSWORD)
    both = tmp_path / "both.key"
    both.write_text(other.read_text() + key_file.read_text())
    AccountWorkspaces(path, Vault.read(both), clock=accounts.clock).save(owners[1], STATE)
    found = {row["username"]: row["data_keys"] for row in accounts.list()}
    # The calendar token of the second account still needs the older key.
    assert found == {ANN: [used], BINH: sorted([used, new]), "student-03": []}


def test_large_values_follow_the_columns_that_cleanup_reads(path, accounts):
    # SQLite reads through every earlier value of a row to reach a column.
    accounts.add(ANN, PASSWORD)
    with connect(path) as db:
        names = [row[1] for row in db.execute("PRAGMA table_info(workspaces)")]
    assert names[-2:] == ["calendar", "state"]


@pytest.mark.parametrize("with_key", [False, True])
def test_a_database_of_an_older_version_is_refused_by_name(settings, path, key_file, with_key):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE accounts (username TEXT PRIMARY KEY, password TEXT)")
    db.close()
    before = path.read_bytes()
    if with_key:
        settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(key_file))
    with pytest.raises(ValueError, match="SMARTNOTICE_DATABASE"):
        open_from_env()
    assert path.read_bytes() == before


def test_a_version_1_database_is_upgraded_with_its_accounts(path, accounts, workspaces, owners):
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE accounts DROP COLUMN expires")
        db.execute("PRAGMA user_version = 1")
    db.close()
    accounts.purge()
    assert [account["username"] for account in accounts.list()] == [ANN, BINH]
    assert workspaces.load(owners[0]) == STATE
    accounts.add("student-03", PASSWORD, lifetime=60)
    with connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


def test_a_database_of_a_later_version_is_refused(settings, path, accounts):
    accounts.add(ANN, PASSWORD)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(ValueError, match="SMARTNOTICE_DATABASE.* version 99") as caught:
        accounts.list()
    # A new path would leave the accounts behind.
    assert "new path" not in str(caught.value)


@pytest.mark.parametrize("kind", ["text", "sqlite"])
def test_a_file_of_another_program_is_refused_by_name(settings, path, key_file, kind):
    if kind == "text":
        path.write_text("An invented note, not a database.\n" * 50)
    else:
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE notes (text TEXT)")
            db.execute("PRAGMA user_version = 1")
        db.close()
    before = path.read_bytes()
    with pytest.raises(ValueError, match="SMARTNOTICE_DATABASE"):
        Accounts.without_key().list()
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(key_file))
    with pytest.raises(ValueError, match="SMARTNOTICE_DATABASE"):
        open_from_env()
    assert path.read_bytes() == before


def test_a_database_replaced_while_the_service_runs_is_a_storage_failure(
    path, accounts, workspaces
):
    accounts.add(ANN, PASSWORD)
    app = create_app(accounts=accounts, workspaces=workspaces)
    with TestClient(app, raise_server_exceptions=False) as client:
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA user_version = 99")
        db.close()
        # Opening a demo runs the periodic cleanup, which must survive the failure.
        assert client.post("/v1/demo", json={}).status_code == 201
        login = client.post("/v1/auth/login", json={"username": ANN, "password": PASSWORD})
    assert (login.status_code, login.json()["code"]) == (503, "storage_unavailable")


def test_importing_the_factory_ignores_stored_accounts(tmp_path, path, owners):
    env = os.environ | {"SMARTNOTICE_DATABASE": str(path)}
    env.pop("SMARTNOTICE_DATA_KEY_FILE", None)
    code = "from smartnotice.app.api import create_app; print(create_app().openapi()['openapi'])"
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


def start_service(tmp_path, code=None, **settings):
    """Import the default service in a new process and run code, by default a login."""
    code = code or (
        "from fastapi.testclient import TestClient; from smartnotice.app.api import app; "
        "api = TestClient(app); "
        "print(api.post('/v1/demo', json={}).status_code, "
        "api.post('/v1/auth/login', json={'username': 'nobody', 'password': 'x'}).status_code)"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("SMARTNOTICE_")}
    env |= {"SMARTNOTICE_STORE": str(tmp_path / "old.sqlite3")} | settings
    return subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )


def test_the_default_service_runs_the_demo_without_a_key(tmp_path, path):
    result = start_service(tmp_path, SMARTNOTICE_DATABASE=str(path))
    assert result.stdout.split() == ["201", "503"], result.stderr
    assert not path.exists()


def test_the_default_service_offers_logins_with_a_key(tmp_path, path, key_file):
    result = start_service(
        tmp_path, SMARTNOTICE_DATABASE=str(path), SMARTNOTICE_DATA_KEY_FILE=str(key_file)
    )
    assert result.stdout.split() == ["201", "401"], result.stderr


def test_the_default_service_stops_when_accounts_have_no_key(tmp_path, path, owners):
    result = start_service(tmp_path, SMARTNOTICE_DATABASE=str(path))
    assert result.returncode == 1
    assert "SMARTNOTICE_DATA_KEY_FILE" in result.stderr.splitlines()[-1]


def test_the_removed_login_setting_stops_the_service(tmp_path, path):
    result = start_service(tmp_path, SMARTNOTICE_DATABASE=str(path), SMARTNOTICE_REQUIRE_LOGIN="1")
    assert result.returncode == 1
    assert "SMARTNOTICE_REQUIRE_LOGIN was removed" in result.stderr.splitlines()[-1]


@pytest.mark.parametrize(
    ("settings", "status"),
    [
        ({}, "201"),
        ({"SMARTNOTICE_REGISTRATION": ""}, "201"),
        ({"SMARTNOTICE_REGISTRATION": "0"}, "403"),
        ({"SMARTNOTICE_REGISTRATION": "no"}, None),
        ({"SMARTNOTICE_MAX_ACCOUNTS": "0"}, None),
    ],
)
def test_the_default_service_registers_accounts_unless_told_otherwise(
    tmp_path, path, key_file, settings, status
):
    code = (
        "from fastapi.testclient import TestClient; from smartnotice.app.api import app; "
        "body = {'username': 'student-03', 'password': 'an invented phrase'}; "
        "print(TestClient(app).post('/v1/auth/register', json=body).status_code)"
    )
    result = start_service(
        tmp_path,
        code,
        SMARTNOTICE_DATABASE=str(path),
        SMARTNOTICE_DATA_KEY_FILE=str(key_file),
        **settings,
    )
    if status:
        assert result.stdout.strip() == status, result.stderr
    else:
        assert result.returncode == 1
        assert next(iter(settings)) in result.stderr.splitlines()[-1]


def test_the_cli_creates_a_key_and_needs_it_for_accounts(settings, tmp_path, path, capsys):
    with pytest.raises(SystemExit):
        main(["account", "add", ANN, "--password-stdin"])
    assert "SMARTNOTICE_DATA_KEY_FILE" in capsys.readouterr().err
    assert not path.exists()

    key = tmp_path / "cli" / "data.key"
    main(["account", "create-key", str(key)])
    assert key.read_text().split(":")[1].strip() not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["account", "create-key", str(key)])
    capsys.readouterr()
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(key))
    main(["account", "list"])
    assert json.loads(capsys.readouterr().out) == []


def test_accounts_can_be_removed_after_the_key_is_lost(settings, tmp_path, path, owners, capsys):
    settings.setenv("SMARTNOTICE_DATA_KEY_FILE", str(tmp_path / "lost.key"))
    main(["account", "disable", ANN])
    main(["account", "delete", ANN])
    capsys.readouterr()
    main(["account", "list"])
    assert [row["username"] for row in json.loads(capsys.readouterr().out)] == [BINH]
    assert [row[0] for row in rows(path, "workspaces")] == [owners[1]]
    with pytest.raises(SystemExit):
        main(["account", "enable", BINH])
    assert "SMARTNOTICE_DATA_KEY_FILE" in capsys.readouterr().err
