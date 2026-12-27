"""Define the SQLite file that holds accounts and the private data they own."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .vault import ID_LENGTH, Vault

DEFAULT_PATH = Path("data/tracker/smartnotice.sqlite3")
RETENTION_SECONDS = 180 * 24 * 3600
SCHEMA_VERSION = 1  # Stored as user_version. Raise it with every change to SCHEMA.
# Private tables reference the random account ID, so deleting an account deletes their
# rows, and a later account with the same username does not inherit them.
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL,
        created REAL NOT NULL,
        last_login REAL,
        disabled INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS logins (
        token_hash TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
        expires REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS logins_by_account ON logins (account_id)",
    """CREATE TABLE IF NOT EXISTS workspaces (
        account_id TEXT PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
        state BLOB NOT NULL,
        calendar_hash TEXT UNIQUE,
        calendar BLOB,
        terms_version INTEGER NOT NULL,
        accepted REAL NOT NULL
    )""",
)


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    """Open one transaction, creating a private file and its tables when needed.

    Raise ValueError for a file that another version or program created.
    """
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")  # Overwrite deleted rows in the file.
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            _create(db)
        with db:
            yield db


def _create(db: sqlite3.Connection) -> None:
    """Add the tables to an empty file, or raise ValueError for any other file."""
    with db:
        # The service and the CLI can open a new file at the same time.
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            raise ValueError(
                "SMARTNOTICE_DATABASE names a file with another format, such as an older"
                " accounts.sqlite3. Choose a new path."
            )
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def purge(db: sqlite3.Connection, now: float) -> None:
    """Delete ended logins, and workspaces without a login for `RETENTION_SECONDS`."""
    db.execute("DELETE FROM logins WHERE expires <= ?", (now,))
    db.execute(
        "DELETE FROM workspaces WHERE max(accepted, coalesce("
        "(SELECT last_login FROM accounts WHERE id = account_id), 0)) <= ?",
        (now - RETENTION_SECONDS,),
    )


def path_from_env() -> Path:
    """Return the path in `SMARTNOTICE_DATABASE`, by default under `data/tracker/`."""
    return Path(os.environ.get("SMARTNOTICE_DATABASE", "").strip() or DEFAULT_PATH)


def open_from_env() -> tuple[Path, Vault] | None:
    """Return the database path and its vault, or None when accounts are not enabled.

    Accounts need `SMARTNOTICE_DATA_KEY_FILE`. Raise ValueError when that file is
    invalid, when it lacks a key that the database uses, when it is not set although the
    database holds accounts, or when the database has another format.
    """
    path = path_from_env()
    key_file = os.environ.get("SMARTNOTICE_DATA_KEY_FILE", "").strip()
    if not key_file:
        if path.exists():
            with connect(path) as db:
                if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                    raise ValueError("The database holds accounts. Set SMARTNOTICE_DATA_KEY_FILE.")
        return None
    try:
        vault = Vault.read(Path(key_file))
    except ValueError as exc:
        raise ValueError(f"SMARTNOTICE_DATA_KEY_FILE: {exc}") from exc
    if path.exists():
        with connect(path) as db:
            query = f"SELECT substr(state, 1, {ID_LENGTH}) FROM workspaces UNION " + (
                f"SELECT substr(calendar, 1, {ID_LENGTH}) FROM workspaces WHERE calendar NOT NULL"
            )
            if not all(
                vault.holds(name.decode("ascii", "replace")) for (name,) in db.execute(query)
            ):
                raise ValueError("SMARTNOTICE_DATA_KEY_FILE lacks a key that the database uses")
    return path, vault
