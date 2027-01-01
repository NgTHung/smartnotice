"""Persist the connected folder and the hashes of finished messages."""

import os
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import ValidationError, field_serializer
from smartnotice.schemas import Record

from .errors import AgentError


def default_path() -> Path:
    """Return a file in the user's local state directory, outside the repository."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local/state") / "smartnotice/agent.json"


class AgentState(Record):
    """Hold no credential, address or mail text.

    `target` is the directory of a folder or the name of a Gmail label.
    `confirmed` is the digest of the accepted pairing, if any.
    """

    connector: Literal["folder", "gmail"]
    target: str
    since: date
    finished: set[str] = set()
    confirmed: str | None = None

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
            raise AgentError("The agent state file is damaged. Disconnect and connect") from None

    def save(self, path: Path) -> None:
        """Replace the file in one step, so an interruption keeps the previous state."""
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".tmp")
        partial.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        partial.replace(path)
