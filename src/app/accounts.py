"""Manage service accounts and login tokens."""

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from threading import Lock

from .database import connect, open_from_env, path_from_env, purge
from .vault import ID_LENGTH, key_id

LOGIN_SECONDS = 12 * 3600
USERNAME = re.compile(r"[a-z0-9._-]{3,32}")
MIN_PASSWORD, MAX_PASSWORD = 12, 128
# N, r and p from the OWASP Password Storage Cheat Sheet. One check needs 16 MiB.
SCRYPT = (2**14, 8, 5)


class AccountExists(ValueError):
    """Report a username that is already in use."""


class AccountsFull(RuntimeError):
    """Refuse a registration when the configured number of accounts exists."""


def token_hash(token: str) -> str:
    """Return the SHA-256 form used to store a token or pairing code."""
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_username(username: str) -> str:
    """Remove outer spaces and case so one account has one spelling."""
    return username.strip().lower()


def _check_password(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"Password must have {MIN_PASSWORD} to {MAX_PASSWORD} characters")


def check_new_account(username: str, password: str) -> None:
    """Raise ValueError if a username or password breaks the rules for a new account.

    The message names the rule and never quotes the input.
    """
    if not USERNAME.fullmatch(normalize_username(username)):
        raise ValueError("Username must have 3 to 32 characters from a-z, 0-9, '.', '_', '-'")
    _check_password(password)


def _digest(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # Vietnamese input methods emit composed or decomposed characters for one password.
    data = unicodedata.normalize("NFKC", password).encode()
    # OpenSSL refuses to run at its default limit of 32 MiB when N or r is raised.
    return hashlib.scrypt(data, salt=salt, n=n, r=r, p=p, maxmem=256 * n * r)


def _encode(salt: bytes, digest: bytes) -> str:
    n, r, p = SCRYPT
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def _protect(password: str) -> str:
    _check_password(password)
    salt = secrets.token_bytes(16)
    return _encode(salt, _digest(password, salt, *SCRYPT))


def _matches(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    actual = _digest(password, bytes.fromhex(salt), int(n), int(r), int(p))
    return hmac.compare_digest(actual, bytes.fromhex(digest))


class Accounts:
    """Manage accounts and their login tokens.

    An account has a random ID that is never reused, unlike its username. The database
    holds salted scrypt password hashes and SHA-256 hashes of login tokens. A login
    ends after `LOGIN_SECONDS`, on logout, or when its account gets a new password,
    is disabled or is deleted. The service and the CLI can use one file at the same
    time. The first added account creates the file.
    """

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock

    @classmethod
    def from_env(cls) -> "Accounts | None":
        """Open the configured database, or return None without a data key file.

        `open_from_env` defines the settings and the ValueError for unsafe ones.
        """
        opened = open_from_env()
        return cls(opened[0]) if opened else None

    @classmethod
    def without_key(cls) -> "Accounts":
        """Open the configured database for commands that read no encrypted data.

        An operator who lost the key can still list, disable and delete accounts.
        """
        return cls(path_from_env())

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with connect(self.path) as db:
            yield db

    def add(
        self,
        username: str,
        password: str,
        *,
        limit: int | None = None,
        lifetime: float | None = None,
    ) -> None:
        """Create an account, which ends after `lifetime` seconds if it gets no workspace.

        Raise ValueError for an invalid username or password, AccountExists for a taken
        username, and AccountsFull if the database already holds `limit` accounts.
        """
        check_new_account(username, password)
        username = normalize_username(username)
        stored = _protect(password)
        now = self.clock()
        expires = None if lifetime is None else now + lifetime
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # Two registrations must not both take the last place.
            if limit is not None:
                (held,) = db.execute("SELECT count(*) FROM accounts").fetchone()
                if held >= limit:
                    raise AccountsFull("Account capacity reached")
            try:
                db.execute(
                    "INSERT INTO accounts (id, username, password, created, expires)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (secrets.token_hex(16), username, stored, now, expires),
                )
            except sqlite3.IntegrityError:
                raise AccountExists("Account already exists") from None

    def _change(self, username: str, statement: str, *values: object) -> None:
        """Change the account and clear its logins, agents and codes together."""
        username = normalize_username(username)
        if not self.path.exists():
            raise ValueError("Unknown account")
        with self._db() as db:
            for table in ("logins", "agents", "pairing_codes"):
                db.execute(
                    f"DELETE FROM {table} WHERE account_id ="
                    " (SELECT id FROM accounts WHERE username = ?)",
                    (username,),
                )
            if db.execute(statement, (*values, username)).rowcount != 1:
                raise ValueError("Unknown account")

    def set_password(self, username: str, password: str) -> None:
        """Replace a password and clear the account's logins, agents and codes."""
        stored = _protect(password)
        self._change(username, "UPDATE accounts SET password = ? WHERE username = ?", stored)

    def set_disabled(self, username: str, disabled: bool) -> None:
        """Set the disabled flag and clear the account's logins, agents and codes."""
        self._change(username, "UPDATE accounts SET disabled = ? WHERE username = ?", int(disabled))

    def delete(self, username: str) -> None:
        """Remove the account and all its private rows."""
        self._change(username, "DELETE FROM accounts WHERE username = ?")

    def close(self, account: str, password: str) -> bool:
        """Delete the account with this ID if the password matches, and report whether it did."""
        with self._db() as db:
            row = db.execute("SELECT password FROM accounts WHERE id = ?", (account,)).fetchone()
        if row is None or not _matches(password, row[0]):
            return False
        with self._db() as db:
            # The operator can reset the password while it is checked.
            query = "DELETE FROM accounts WHERE id = ? AND password = ?"
            return db.execute(query, (account, row[0])).rowcount == 1

    def username(self, account: str) -> str | None:
        """Return the username of an account ID, or None if the account was deleted."""
        with self._db() as db:
            row = db.execute("SELECT username FROM accounts WHERE id = ?", (account,)).fetchone()
        return row[0] if row else None

    def list(self) -> list[dict[str, object]]:
        """Return username, UTC creation time, disabled state and data key IDs by username.

        `data_keys` lists the keys that the stored data of the account needs.
        """
        if not self.path.exists():
            return []
        with self._db() as db:
            rows = db.execute(
                f"SELECT username, created, disabled, substr(state, 1, {ID_LENGTH}),"
                f" substr(calendar, 1, {ID_LENGTH})"
                " FROM accounts LEFT JOIN workspaces ON account_id = id ORDER BY username"
            )
            return [
                {
                    "username": username,
                    "created": datetime.fromtimestamp(created, UTC).isoformat(timespec="seconds"),
                    "disabled": bool(disabled),
                    "data_keys": sorted({key_id(name) for name in names if name}),
                }
                for username, created, disabled, *names in rows
            ]

    def login(self, username: str, password: str) -> str | None:
        """Return a new login token, or None if the credentials do not allow a login."""
        username = normalize_username(username)
        row = None
        if self.path.exists():
            with self._db() as db:
                row = db.execute(
                    "SELECT password FROM accounts WHERE username = ?", (username,)
                ).fetchone()
        # Check a placeholder for an unknown username, so response time does not reveal
        # which accounts exist.
        stored = row[0] if row else _encode(bytes(16), bytes(64))
        if not _matches(password, stored) or row is None:
            return None
        token, now = secrets.token_urlsafe(32), self.clock()
        with self._db() as db:
            purge(db, now)  # A late login must not revive an expired workspace.
            # The CLI can reset or disable the account while the password is checked.
            cursor = db.execute(
                "INSERT INTO logins SELECT ?, id, ? FROM accounts"
                " WHERE username = ? AND password = ? AND disabled = 0",
                (token_hash(token), now + LOGIN_SECONDS, username, row[0]),
            )
            if cursor.rowcount != 1:
                return None
            db.execute("UPDATE accounts SET last_login = ? WHERE username = ?", (now, username))
            return token

    def owner(self, login: str) -> str | None:
        """Return the account ID behind a token hash, or None if that login has ended."""
        if not self.path.exists():
            return None
        with self._db() as db:
            query = "SELECT account_id FROM logins WHERE token_hash = ? AND expires > ?"
            row = db.execute(query, (login, self.clock())).fetchone()
        return row[0] if row else None

    def purge(self) -> None:
        """Delete expired logins, unused registrations, pairing codes and workspaces."""
        if self.path.exists():
            with self._db() as db:
                purge(db, self.clock())

    def logout(self, login: str) -> None:
        """End the login with this token hash."""
        if self.path.exists():
            with self._db() as db:
                db.execute("DELETE FROM logins WHERE token_hash = ?", (login,))


class LoginThrottle:
    """Limit attempts per key within a fixed window, in memory.

    A key is a username, an account ID or a client address. Unknown usernames count as well, so a
    pause does not reveal an account. When more than `capacity` keys are tracked,
    the oldest window is dropped.
    """

    def __init__(
        self,
        *,
        attempts: int = 10,
        window: float = 900,
        capacity: int = 10000,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.attempts = attempts
        self.window = window
        self.capacity = capacity
        self.clock = clock
        self._seen: dict[str, tuple[float, int]] = {}
        self._guard = Lock()

    def __len__(self) -> int:
        return len(self._seen)

    def wait(self, key: str) -> int:
        """Count one attempt and return 0, or return the seconds until the next is allowed."""
        now = self.clock()
        with self._guard:
            started, count = self._seen.get(key, (now, 0))
            if now - started >= self.window:
                del self._seen[key]
                started, count = now, 0
            if count >= self.attempts:
                return ceil(started + self.window - now)
            self._seen[key] = (started, count + 1)
            if len(self._seen) > self.capacity:
                del self._seen[next(iter(self._seen))]
            return 0

    def clear(self, key: str) -> None:
        """Forget the attempts of a key after a successful login."""
        with self._guard:
            self._seen.pop(key, None)
