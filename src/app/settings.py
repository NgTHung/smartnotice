"""Read service settings from environment variables."""

import os


def flag_from_env(name: str, default: bool = False) -> bool:
    """Return True for 1, False for 0 and the default for empty or unset.

    Other values raise ValueError, which names the variable but not its value.
    """
    value = os.environ.get(name, "").strip()
    if value not in {"", "0", "1"}:
        raise ValueError(f"{name} must be 0 or 1")
    return value == "1" if value else default


def whole_number_from_env(name: str, default: int, highest: int) -> int:
    """Return a number from 1 to highest, or the default for empty or unset.

    Other values raise ValueError, which names the variable but not its value.
    """
    value = os.environ.get(name, "").strip() or str(default)
    # Limit the length first, because int() rejects very long numbers itself.
    if not (value.isdecimal() and len(value) < 10 and 1 <= int(value) <= highest):
        raise ValueError(f"{name} must be a whole number from 1 to {highest}")
    return int(value)


def refuse_removed_login_setting() -> None:
    """Raise ValueError while `SMARTNOTICE_REQUIRE_LOGIN` is 1.

    Stored data always needs a login now, and the demo is always open. An operator who
    asked for a closed service must learn this before the service starts.
    """
    if flag_from_env("SMARTNOTICE_REQUIRE_LOGIN"):
        raise ValueError(
            "SMARTNOTICE_REQUIRE_LOGIN was removed. Stored data always needs a login, and the"
            " demo is open. Unset it, and set SMARTNOTICE_REGISTRATION=0 to close registration."
        )
