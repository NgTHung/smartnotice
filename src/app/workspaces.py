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
        return self._active_value(account, "terms_version")

    def accept_terms(self, account: str, version: int) -> bool:
        """Record the acceptance time and terms version, or return False without a workspace."""
        with self._db() as db:
            query = "UPDATE workspaces SET terms_version = ?, accepted = ? WHERE account_id = ?"
            return db.execute(query, (version, self.clock(), account)).rowcount == 1

    def ends(self, account: str) -> float | None:
        """Return workspace expiry in epoch seconds, or None without a workspace."""
        last_activity = self._active_value(account, WORKSPACE_ACTIVITY)
        return last_activity + RETENTION_SECONDS if last_activity is not None else None

    def _active_value(self, account: str, column: str) -> str | float | bytes | None:
        with connect(self.path) as db:
            query = (
                f"SELECT {column} FROM workspaces WHERE account_id = ? AND {WORKSPACE_ACTIVITY} > ?"
            )
            row = db.execute(query, (account, self.clock() - RETENTION_SECONDS)).fetchone()
        return row[0] if row else None

    def load(self, account: str) -> str | None:
        """Return the account's snapshot, or None without a workspace."""
        sealed = self._active_value(account, "state")
        return self.vault.open(sealed, _state(account)) if sealed is not None else None

    def save(self, account: str, state: str, agent_id: str | None = None) -> bool:
        """Replace the snapshot if the workspace exists and any specified agent is authorized."""
        sealed = self.vault.seal(state, _state(account))
        if agent_id is not None:
            with connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                query = (
                    "UPDATE workspaces SET state = ? WHERE account_id = ?"
                    f" AND {WORKSPACE_ACTIVITY} > ?"
                    " AND EXISTS (SELECT 1 FROM agents JOIN accounts"
                    " ON accounts.id = agents.account_id"
                    " WHERE agents.account_id = workspaces.account_id"
                    " AND agents.id = ? AND disabled = 0)"
                )
                return (
                    db.execute(
                        query, (sealed, account, self.clock() - RETENTION_SECONDS, agent_id)
                    ).rowcount
                    == 1
                )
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
        sealed = self._active_value(account, "calendar")
        return self.vault.open(sealed, _calendar(account)) if sealed is not None else None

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
