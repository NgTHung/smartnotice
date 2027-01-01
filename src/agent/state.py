"""Persist the connected folder and the hashes of finished messages."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import ValidationError, field_serializer
from smartnotice.schemas import Record

from .errors import AgentError

if os.name == "nt":
    import msvcrt
else:
    import fcntl


RECONNECT = "The mail connection is outdated or its credential changed. Disconnect and connect"


def default_path() -> Path:
    """Return a file in the user's local state directory, outside the repository."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local/state") / "smartnotice/agent.json"


@contextmanager
def state_lock() -> Iterator[None]:
    """Serialize state and credential changes across this user's agent processes."""
    # All --state files share the same keyring entries, so they also share this lock.
    path = default_path().with_name("agent.lock")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as lock:
            lock.seek(0)
            try:
                if os.name == "nt":
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX)
            except OSError:
                raise AgentError("Could not lock the agent state. Try again") from None
            # Closing the descriptor releases the OS lock, including on process exit.
            yield
    except OSError:
        raise AgentError("Could not access the agent state") from None


class DamagedState(AgentError):
    """Indicate that the saved state cannot be read as an agent connection."""


class AgentState(Record):
    """Hold no credential, address or mail text.

    `target` is the directory of a folder or the name of a Gmail label.
    `confirmed` is the digest of the accepted pairing and connection, if any.
    """

    connector: Literal["folder", "gmail"]
    target: str
    since: date
    finished: set[str] = set()
    confirmed: str | None = None
    connection_id: str | None = None

    @field_serializer("finished")
    def _sorted(self, value: set[str]) -> list[str]:
        return sorted(value)

    @classmethod
    def load(cls, path: Path) -> "AgentState":
        """Read a saved state. Raise AgentError when it is missing or damaged."""
        try:
            return cls.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            raise AgentError("No mail is connected. Run `smartnotice agent connect`") from None
        except ValidationError:
            raise DamagedState("The agent state file is damaged. Disconnect and connect") from None

    def save(self, path: Path, *, create: bool = False) -> None:
        """Replace the state under state_lock, requiring the same connection unless creating it."""
        if create:
            if path.exists():
                raise AgentError(
                    "Mail is already connected. Run `smartnotice agent disconnect` first"
                )
        elif self.load(path).connection_id != self.connection_id:
            raise AgentError("The mail connection changed. Run `smartnotice agent run` again")
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
            partial = Path(file.name)
            try:
                file.write(self.model_dump_json(indent=2).encode("utf-8"))
                file.close()
                partial.replace(path)
            finally:
                file.close()
                partial.unlink(missing_ok=True)
