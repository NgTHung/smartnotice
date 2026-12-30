"""Keep opt-in saved workspaces and their calendar tokens in one SQLite file."""

import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

RETENTION_SECONDS = 90 * 24 * 3600
DEFAULT_PATH = Path("data/tracker/workspaces.sqlite3")
SCHEMA = """CREATE TABLE IF NOT EXISTS workspaces (
    key_hash TEXT PRIMARY KEY,
    feed TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL,
    updated REAL NOT NULL
)"""


def path_from_env() -> Path:
    """Return the path in `SMARTNOTICE_STORE`, by default under `data/tracker/`."""
    return Path(os.environ.get("SMARTNOTICE_STORE", DEFAULT_PATH))


class StoreFull(RuntimeError):
    """Reject a new saved workspace when the configured limit is reached."""


class Store:
    """Persist workspace snapshots by key hash and serve them by calendar token.

    Each row holds a `Snapshot` JSON document: prepared, redacted notice text, the
    profile and the change history. Raw MIME bytes, consent references and the
    workspace key itself stay out; the key is stored as a SHA-256 hash. A row
    expires `RETENTION_SECONDS` after the last change or reopened session. Reading
    the calendar does not extend it. The file is created on the first save only.
    """

    def __init__(self, path: Path, *, limit: int = 1000, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.limit = limit
        self.clock = clock

    @classmethod
    def from_env(cls) -> "Store":
        """Use `SMARTNOTICE_STORE` as the file path, or `data/tracker/` under the cwd."""
        return cls(path_from_env())

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(SCHEMA)
            if new:
                os.chmod(self.path, 0o600)
            cutoff = self.clock() - RETENTION_SECONDS
            db.execute("DELETE FROM workspaces WHERE updated < ?", (cutoff,))
            yield db

    def create(self, key_hash: str, feed: str, state: str) -> None:
        """Insert a new saved workspace or raise StoreFull."""
        with self._db() as db:
            if db.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] >= self.limit:
                raise StoreFull("Saved workspace capacity reached")
            db.execute(
                "INSERT INTO workspaces VALUES (?, ?, ?, ?)", (key_hash, feed, state, self.clock())
            )

    def save(self, key_hash: str, state: str) -> bool:
        """Replace a saved snapshot; return False if the workspace expired or was deleted."""
        if not self.path.exists():
            return False
        with self._db() as db:
            cursor = db.execute(
                "UPDATE workspaces SET state = ?, updated = ? WHERE key_hash = ?",
                (state, self.clock(), key_hash),
            )
            return cursor.rowcount == 1

    def load(self, key_hash: str) -> tuple[str, str] | None:
        """Return `(feed, state)` for a reopened workspace and extend its retention."""
        if not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute(
                "SELECT feed, state FROM workspaces WHERE key_hash = ?", (key_hash,)
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE workspaces SET updated = ? WHERE key_hash = ?", (self.clock(), key_hash)
                )
            return row

    def by_feed(self, feed: str) -> str | None:
        """Return the snapshot behind a calendar token without extending retention."""
        if not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute("SELECT state FROM workspaces WHERE feed = ?", (feed,)).fetchone()
            return row[0] if row else None

    def rotate(self, key_hash: str, feed: str) -> bool:
        """Replace the calendar token so the previous subscription URL stops working."""
        with self._db() as db:
            cursor = db.execute(
                "UPDATE workspaces SET feed = ? WHERE key_hash = ?", (feed, key_hash)
            )
            return cursor.rowcount == 1

    def delete(self, key_hash: str) -> None:
        """Remove a saved workspace and its calendar token."""
        if self.path.exists():
            with self._db() as db:
                db.execute("DELETE FROM workspaces WHERE key_hash = ?", (key_hash,))

    def purge(self) -> None:
        """Delete workspaces past retention."""
        if self.path.exists():
            with self._db():
                pass
