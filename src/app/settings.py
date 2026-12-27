"""Read service settings from environment variables."""

import os


def flag_from_env(name: str) -> bool:
    """Return True for 1 and False for 0, empty or unset.

    Other values raise ValueError, which names the variable but not its value.
    """
    value = os.environ.get(name, "").strip()
    if value not in {"", "0", "1"}:
        raise ValueError(f"{name} must be 0 or 1")
    return value == "1"
