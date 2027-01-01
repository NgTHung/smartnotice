"""Define the SQLite file that holds accounts and the private data they own."""

import logging
import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from . import store
from .vault import ID_LENGTH, Vault, key_id

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("data/tracker/smartnotice.sqlite3")
RETENTION_SECONDS = 180 * 24 * 3600
WORKSPACE_ACTIVITY = (
    "max(accepted, coalesce((SELECT last_login FROM accounts WHERE id = workspaces.account_id), 0))"
)
APPLICATION_ID = 0x536D4E6F  # Stored in the file, so other programs' databases are refused.
SCHEMA_VERSION = 3  # Stored as user_version. Raise it with every change to SCHEMA.
# An unused registration ends at `expires`. Creating its workspace clears the value.
ADD_EXPIRES = "ALTER TABLE accounts ADD COLUMN expires REAL"  # From version 1 to 2.
# Private tables reference the random account ID, so deleting an account deletes their
# rows, and a later account with the same username does not inherit them. Large values
# stand last, because SQLite reads through the earlier values of a row to reach a column.
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL,
        created REAL NOT NULL,
        last_login REAL,
        disabled INTEGER NOT NULL DEFAULT 0,
        expires REAL
    )""",
    """CREATE TABLE IF NOT EXISTS logins (
        token_hash TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
        expires REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS logins_by_account ON logins (account_id)",
    """CREATE TABLE IF NOT EXISTS workspaces (
        account_id TEXT PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
        terms_version INTEGER NOT NULL,
        accepted REAL NOT NULL,
        calendar_hash TEXT UNIQUE,
        calendar BLOB,
        state BLOB NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS agents (
        id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES workspaces (account_id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        paired REAL NOT NULL,
        last_upload REAL
    )""",
    """CREATE TABLE IF NOT EXISTS pairing_codes (
        account_id TEXT PRIMARY KEY REFERENCES workspaces (account_id) ON DELETE CASCADE,
        code_hash TEXT NOT NULL UNIQUE,
        expires REAL NOT NULL
    )""",
)


class WrongDatabase(sqlite3.DatabaseError, ValueError):
    """Report a configured file that this version did not create.

    As a ValueError it stops startup and the CLI. As a DatabaseError it counts as a
    storage failure in a running service.
    """

    def __init__(self, version: int | None = None) -> None:
        """Take the schema version if another SmartNotice release wrote the file."""
        super().__init__(
            "SMARTNOTICE_DATABASE names a file with another format, such as an older"
            " accounts.sqlite3. Choose a new path."
            if version is None
            else f"SMARTNOTICE_DATABASE names a file with schema version {version}, but this"
            f" release supports version {SCHEMA_VERSION}. Run a release that supports the file."
        )


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    """Open one transaction, creating a private file and its tables when needed.

    Raise WrongDatabase for a file that another version or program created.
    """
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db:
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")  # Overwrite deleted rows in the file.
            if _format(db) != (APPLICATION_ID, SCHEMA_VERSION):
                _create(db)
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_NOTADB:
                raise WrongDatabase from exc
            raise
        with db:
            yield db


def _format(db: sqlite3.Connection) -> tuple[int, int]:
    """Return the application ID and schema version, which are zero in a new file."""
    return tuple(
        db.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")
    )


def _create(db: sqlite3.Connection) -> None:
    """Add the tables to an empty file or upgrade a version 1 or 2 file.

    Raise WrongDatabase for any other file.
    """
    with db:
        # The service and the CLI can open a new file at the same time.
        db.execute("BEGIN IMMEDIATE")
        found = _format(db)
        if found == (APPLICATION_ID, SCHEMA_VERSION):
            return
        if found[0] == APPLICATION_ID:
            if found[1] not in (1, 2):
                raise WrongDatabase(found[1])
            if found[1] == 1:
                db.execute(ADD_EXPIRES)
        elif any(found) or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            raise WrongDatabase
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def purge(db: sqlite3.Connection, now: float) -> None:
    """Delete expired logins, unused registrations, pairing codes and workspaces.

    A workspace ends `RETENTION_SECONDS` after the later of terms acceptance and the last login.
    """
    db.execute("DELETE FROM logins WHERE expires <= ?", (now,))
    db.execute("DELETE FROM accounts WHERE expires <= ?", (now,))
    db.execute(
        f"DELETE FROM workspaces WHERE {WORKSPACE_ACTIVITY} <= ?", (now - RETENTION_SECONDS,)
    )
    db.execute("DELETE FROM pairing_codes WHERE expires <= ?", (now,))


def path_from_env() -> Path:
    """Return the path in `SMARTNOTICE_DATABASE`, by default under `data/tracker/`.

    Raise ValueError when `SMARTNOTICE_STORE` names the same file, because both formats
    have a `workspaces` table. Log a warning when `SMARTNOTICE_ACCOUNTS` is set or an
    `accounts.sqlite3` file is beside the database, because neither is read any more.
    """
    path = Path(os.environ.get("SMARTNOTICE_DATABASE", "").strip() or DEFAULT_PATH)
    saved = store.path_from_env()
    if path.resolve() == saved.resolve() or (
        path.exists() and saved.exists() and path.samefile(saved)
    ):
        raise ValueError("SMARTNOTICE_DATABASE and SMARTNOTICE_STORE must name different files")
    if os.environ.get("SMARTNOTICE_ACCOUNTS", "").strip():
        logger.warning("SMARTNOTICE_ACCOUNTS is ignored. Set SMARTNOTICE_DATABASE instead.")
    old = path.with_name("accounts.sqlite3")
    if old.name != path.name and old.exists():
        logger.warning(
            "The accounts.sqlite3 file beside the database is no longer read. Create its accounts"
            " again, then delete the file, because it holds password hashes."
        )
    return path


def open_from_env(*, clock: Callable[[], float] = time.time) -> tuple[Path, Vault] | None:
    """Return the database path and its vault, or None when accounts are not enabled.

    Accounts need `SMARTNOTICE_DATA_KEY_FILE`. Raise ValueError when that file is
    invalid, when it lacks a key that the database uses, when it is not set although the
    database holds accounts, or when `path_from_env` or `connect` refuses the file. With
    a valid key file, delete expired workspaces first, because they no longer need their
    key. They stay deleted when the key check then fails.
    """
    path = path_from_env()
    key_file = os.environ.get("SMARTNOTICE_DATA_KEY_FILE", "").strip()
    if not key_file:
        if path.exists():
            with connect(path) as db:
                if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                    raise ValueError(
                        "The database holds accounts. Set SMARTNOTICE_DATA_KEY_FILE. With Docker,"
                        " also pass compose.accounts.yaml to every Compose command."
                    )
        return None
    try:
        vault = Vault.read(Path(key_file))
    except ValueError as exc:
        raise ValueError(f"SMARTNOTICE_DATA_KEY_FILE: {exc}") from exc
    if path.exists():
        with connect(path) as db:
            purge(db, clock())
        # A separate transaction, so that a failed check does not restore deleted rows.
        with connect(path) as db:
            query = f"SELECT substr(state, 1, {ID_LENGTH}) FROM workspaces UNION " + (
                f"SELECT substr(calendar, 1, {ID_LENGTH}) FROM workspaces WHERE calendar NOT NULL"
            )
            names = sorted(key_id(name) for (name,) in db.execute(query))
        if missing := [name for name in names if not vault.holds(name)]:
            raise ValueError(
                "SMARTNOTICE_DATA_KEY_FILE lacks a key that the database uses."
                f" Missing key IDs: {', '.join(missing)}. The command `smartnotice account list`"
                " shows the accounts that use them."
            )
    return path, vault
