"""Read workspaces that earlier versions saved under a key, until they expire or move."""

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


class Store:
    """Find old workspaces by key hash and serve them by calendar token.

    Each row holds an unencrypted `Snapshot` JSON document. No new rows are written.
    A row ends `RETENTION_SECONDS` after its last change, or when its owner moves it to
    an account. A missing file counts as empty and is not created.
    """

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock

    @classmethod
    def from_env(cls) -> "Store":
        """Use `SMARTNOTICE_STORE` as the file path, or `data/tracker/` under the cwd."""
        return cls(path_from_env())

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(SCHEMA)
            cutoff = self.clock() - RETENTION_SECONDS
            db.execute("DELETE FROM workspaces WHERE updated < ?", (cutoff,))
            yield db

    def load(self, key_hash: str) -> tuple[str, str] | None:
        """Return `(feed, state)` of a workspace, or None."""
        if not self.path.exists():
            return None
        with self._db() as db:
            query = "SELECT feed, state FROM workspaces WHERE key_hash = ?"
            return db.execute(query, (key_hash,)).fetchone()

    def by_feed(self, feed: str) -> str | None:
        """Return the snapshot behind a calendar token, or None."""
        if not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute("SELECT state FROM workspaces WHERE feed = ?", (feed,)).fetchone()
            return row[0] if row else None

    def delete(self, key_hash: str) -> None:
        """Remove a workspace and its calendar token."""
        if self.path.exists():
            with self._db() as db:
                db.execute("DELETE FROM workspaces WHERE key_hash = ?", (key_hash,))

    def purge(self) -> None:
        """Delete workspaces past retention."""
        if self.path.exists():
            with self._db():
                pass
