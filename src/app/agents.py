"""Store paired computers and one-time codes for account workspaces."""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex, token_urlsafe
from sqlite3 import Connection
from typing import NamedTuple

from .accounts import token_hash
from .database import RETENTION_SECONDS, WORKSPACE_ACTIVITY, connect, purge
from .errors import LoginRequired
from .spaces import random_code

MAX_AGENTS = 5
CODE_SECONDS = 600
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


class AgentsFull(RuntimeError):
    """Report that the workspace already has five paired computers."""


class Agent(NamedTuple):
    """Identify a paired computer, its account and its display name."""

    id: str
    account: str
    name: str


class Agents:
    """Pair computers with workspaces and store hashes of their tokens and codes."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock

    @contextmanager
    def _db(self) -> Iterator[tuple[Connection, float]]:
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            purge(db, now)
            yield db, now

    def new_code(self, account: str, login: str) -> str:
        """Replace the account's code with one valid for CODE_SECONDS.

        The issuing login must still be valid. Raise LoginRequired if it ended,
        AgentsFull at capacity, or ValueError without an active workspace.
        """
        with self._db() as (db, now):
            authorized = db.execute(
                "SELECT 1 FROM logins JOIN accounts ON id = account_id"
                " WHERE token_hash = ? AND account_id = ? AND logins.expires > ? AND disabled = 0",
                (login, account, now),
            ).fetchone()
            if authorized is None:
                raise LoginRequired("Log in first")
            active = db.execute(
                "SELECT 1 FROM workspaces JOIN accounts ON id = account_id"
                " WHERE account_id = ? AND disabled = 0",
                (account,),
            ).fetchone()
            if active is None:
                raise ValueError("No active workspace")
            query = "SELECT count(*) FROM agents WHERE account_id = ?"
            (count,) = db.execute(query, (account,)).fetchone()
            if count >= MAX_AGENTS:
                raise AgentsFull("Paired computer capacity reached")
            while True:
                code = random_code(CODE_ALPHABET, 8)
                cursor = db.execute(
                    "INSERT INTO pairing_codes (account_id, code_hash, expires) VALUES (?, ?, ?)"
                    " ON CONFLICT(code_hash) DO NOTHING"
                    " ON CONFLICT(account_id) DO UPDATE"
                    " SET code_hash = excluded.code_hash, expires = excluded.expires",
                    (account, token_hash(code), now + CODE_SECONDS),
                )
                if cursor.rowcount:
                    return f"{code[:4]}-{code[4:]}"

    def pair(self, code: str, name: str) -> str | None:
        """Consume a valid code and return a token, or None for an invalid or ended code.

        Case, spaces and hyphens in the code are ignored.
        """
        normalized = "".join(code.split()).replace("-", "").upper()
        with self._db() as (db, now):
            row = db.execute(
                "DELETE FROM pairing_codes WHERE code_hash = ? RETURNING account_id",
                (token_hash(normalized),),
            ).fetchone()
            if row is None:
                return None
            token = token_urlsafe(32)
            db.execute(
                "INSERT INTO agents (id, account_id, token_hash, name, paired)"
                " VALUES (?, ?, ?, ?, ?)",
                (token_hex(16), row[0], token_hash(token), name, now),
            )
            return token

    def owner(self, token: str) -> Agent | None:
        """Return the computer for a valid token, or None if the pairing has ended."""
        if not self.path.exists():
            return None
        with connect(self.path) as db:
            query = (
                "SELECT agents.id, agents.account_id, agents.name FROM workspaces"
                " JOIN accounts ON accounts.id = workspaces.account_id"
                " JOIN agents USING (account_id)"
                f" WHERE agents.token_hash = ? AND disabled = 0 AND {WORKSPACE_ACTIVITY} > ?"
            )
            row = db.execute(
                query, (token_hash(token), self.clock() - RETENTION_SECONDS)
            ).fetchone()
        return Agent(*row) if row else None

    def list(self, account: str) -> list[dict]:
        """Return id, name, paired and last_upload for each computer, oldest first.

        Times are epoch seconds. The last upload is None before the first upload.
        """
        with self._db() as (db, _):
            rows = db.execute(
                "SELECT id, name, paired, last_upload FROM agents"
                " WHERE account_id = ? ORDER BY paired, rowid",
                (account,),
            )
            return [
                {"id": id_, "name": name, "paired": paired, "last_upload": last_upload}
                for id_, name, paired, last_upload in rows
            ]

    def uploaded(self, agent_id: str) -> None:
        """Record the upload time in epoch seconds if the computer is paired."""
        with connect(self.path) as db:
            db.execute("UPDATE agents SET last_upload = ? WHERE id = ?", (self.clock(), agent_id))

    def revoke(self, account: str, agent_id: str) -> bool:
        """Revoke the account's computer and report whether it was paired."""
        with self._db() as (db, _):
            query = "DELETE FROM agents WHERE account_id = ? AND id = ?"
            return db.execute(query, (account, agent_id)).rowcount == 1
