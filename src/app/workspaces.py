"""Store one encrypted workspace for each account."""

import hashlib
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection, IntegrityError

from .database import RETENTION_SECONDS, WORKSPACE_ACTIVITY, connect, purge
from .vault import Vault

TERMS_VERSION = 2  # Raise it when the storage notice in the dashboard changes its meaning.


def _state(account: str) -> str:
    return f"workspaces.state:{account}"


def _calendar(account: str) -> str:
    return f"workspaces.calendar:{account}"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AccountWorkspaces:
    """Read and change the workspace of one account at a time.

    Every method except `by_calendar` and `accounts` takes the account ID from a checked
    login and reaches that account's row only. The file holds the `Snapshot` document and the
    calendar token encrypted, a hash of the token, and the version and time of the
    accepted storage terms. A workspace ends with its account, on `delete`, or 180 days
    after terms acceptance or the last login, whichever is later. Damaged data and a
    lost key raise DecryptionError.
    """

    def __init__(self, path: Path, vault: Vault, *, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.vault = vault
        self.clock = clock

    @contextmanager
    def _db(self) -> Iterator[Connection]:
        with connect(self.path) as db:
            purge(db, self.clock())
            yield db

    def create(self, account: str, state: str, terms_version: int) -> None:
        """Store a first snapshot after the user accepted this version of the storage terms.

        The account then no longer expires.

        Raise ValueError for an unknown account or one that already has a workspace.
        """
        sealed = self.vault.seal(state, _state(account))
        with self._db() as db:
            try:
                db.execute(
                    "INSERT INTO workspaces (account_id, state, terms_version, accepted)"
                    " VALUES (?, ?, ?, ?)",
                    (account, sealed, terms_version, self.clock()),
                )
                db.execute("UPDATE accounts SET expires = NULL WHERE id = ?", (account,))
            except IntegrityError:
                raise ValueError("Unknown account or existing workspace") from None

    def terms(self, account: str) -> int | None:
        """Return the workspace's accepted terms version, or None without a workspace."""
        with self._db() as db:
            query = "SELECT terms_version FROM workspaces WHERE account_id = ?"
            row = db.execute(query, (account,)).fetchone()
        return row[0] if row else None

    def accept_terms(self, account: str, version: int) -> None:
        """Record the terms version and current acceptance time for an existing workspace."""
        with self._db() as db:
            query = "UPDATE workspaces SET terms_version = ?, accepted = ? WHERE account_id = ?"
            db.execute(query, (version, self.clock(), account))

    def ends(self, account: str) -> float | None:
        """Return workspace expiry in epoch seconds, or None without a workspace."""
        with self._db() as db:
            query = f"SELECT {WORKSPACE_ACTIVITY} + ? FROM workspaces WHERE account_id = ?"
            row = db.execute(query, (RETENTION_SECONDS, account)).fetchone()
        return row[0] if row else None

    def load(self, account: str) -> str | None:
        """Return the account's snapshot, or None without a workspace."""
        with self._db() as db:
            query = "SELECT state FROM workspaces WHERE account_id = ?"
            row = db.execute(query, (account,)).fetchone()
        return self.vault.open(row[0], _state(account)) if row else None

    def save(self, account: str, state: str) -> bool:
        """Replace the account's snapshot; return False if it has no workspace."""
        sealed = self.vault.seal(state, _state(account))
        with self._db() as db:
            query = "UPDATE workspaces SET state = ? WHERE account_id = ?"
            return db.execute(query, (sealed, account)).rowcount == 1

    def replace(self, account: str, state: str, token: str) -> bool:
        """Replace the snapshot and calendar token together; return False without a workspace."""
        sealed = self.vault.seal(state, _state(account))
        calendar = self.vault.seal(token, _calendar(account))
        with self._db() as db:
            cursor = db.execute(
                "UPDATE workspaces SET state = ?, calendar_hash = ?, calendar = ?"
                " WHERE account_id = ?",
                (sealed, _hash(token), calendar, account),
            )
            return cursor.rowcount == 1

    def set_calendar(self, account: str, token: str | None) -> bool:
        """Replace or remove the calendar token; return False without a workspace.

        The previous token stops working at once.
        """
        sealed = self.vault.seal(token, _calendar(account)) if token else None
        with self._db() as db:
            cursor = db.execute(
                "UPDATE workspaces SET calendar_hash = ?, calendar = ? WHERE account_id = ?",
                (_hash(token) if token else None, sealed, account),
            )
            return cursor.rowcount == 1

    def calendar(self, account: str) -> str | None:
        """Return the account's calendar token, or None."""
        with self._db() as db:
            query = "SELECT calendar FROM workspaces WHERE account_id = ?"
            row = db.execute(query, (account,)).fetchone()
        return self.vault.open(row[0], _calendar(account)) if row and row[0] else None

    def by_calendar(self, token: str) -> str | None:
        """Return the snapshot behind a calendar token, which needs no login.

        A disabled account has no readable calendar until it is enabled again.
        """
        with self._db() as db:
            query = (
                "SELECT account_id, state FROM workspaces JOIN accounts ON id = account_id"
                " WHERE calendar_hash = ? AND disabled = 0"
            )
            row = db.execute(query, (_hash(token),)).fetchone()
        return self.vault.open(row[1], _state(row[0])) if row else None

    def accounts(self) -> list[str]:
        """Return the IDs of all accounts with a workspace."""
        with self._db() as db:
            return [account for (account,) in db.execute("SELECT account_id FROM workspaces")]

    def delete(self, account: str) -> None:
        """Remove the workspace with its calendar token, agents and codes."""
        with self._db() as db:
            db.execute("DELETE FROM workspaces WHERE account_id = ?", (account,))
