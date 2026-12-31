"""Encrypt private database values with a key kept in a separate file."""

import base64
import hashlib
import os
import re
import secrets
from collections.abc import Mapping
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES, NONCE_BYTES = 32, 12
ID_LENGTH = 8
_LINE = re.compile(rf"([0-9a-f]{{{ID_LENGTH}}}):([A-Za-z0-9+/]{{43}}=)")


class DecryptionError(ValueError):
    """Report a value that is damaged, moved to another row or sealed with a lost key."""


class Vault:
    """Seal values with AES-256-GCM.

    A sealed value holds the ID of its key, a random nonce and the ciphertext. The
    context, such as a column and row ID, is authenticated but not stored, so a value
    copied to another row does not open. The first key seals new values; the others
    only open older ones.
    """

    def __init__(self, keys: Mapping[str, bytes]) -> None:
        """Take 32-byte keys by ID, with the key for new values first."""
        if not keys:
            raise ValueError("A vault needs a key")
        self._ciphers = {name: AESGCM(key) for name, key in keys.items()}
        self._current = next(iter(self._ciphers))

    @classmethod
    def read(cls, path: Path) -> "Vault":
        """Load a UTF-8 key file with one `id:base64` line per key.

        A byte order mark is allowed, because some Windows editors add one. Raise
        ValueError for a missing, unreadable or invalid file, or for a key that does not
        match its ID, as after a copying mistake. The message never quotes the content of
        the file.
        """
        try:
            lines = Path(path).read_text(encoding="utf-8-sig").split()
        except OSError as exc:
            raise ValueError("The data key file cannot be read") from exc
        except UnicodeDecodeError:
            # The original error holds the content of the file.
            raise ValueError("The data key file must be saved as UTF-8 text") from None
        matches = [_LINE.fullmatch(line) for line in lines]
        if not matches or not all(matches):
            raise ValueError("The data key file is empty or invalid")
        keys = {match[1]: base64.b64decode(match[2]) for match in matches}
        if len(keys) != len(matches):
            raise ValueError("The data key file repeats a key ID")
        if any(name != _name(key) for name, key in keys.items()):
            raise ValueError("The data key file holds a key that does not match its ID")
        return cls(keys)

    def seal(self, value: str, context: str) -> bytes:
        """Encrypt text for one context."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        sealed = self._ciphers[self._current].encrypt(nonce, value.encode(), context.encode())
        return self._current.encode() + nonce + sealed

    def open(self, sealed: bytes, context: str) -> str:
        """Decrypt a sealed value, or raise DecryptionError."""
        cipher = self._ciphers.get(key_id(sealed))
        if cipher is None:
            raise DecryptionError("The key of this value is not in the data key file")
        nonce, body = sealed[ID_LENGTH : ID_LENGTH + NONCE_BYTES], sealed[ID_LENGTH + NONCE_BYTES :]
        try:
            return cipher.decrypt(nonce, body, context.encode()).decode()
        except (InvalidTag, ValueError) as exc:
            raise DecryptionError("This value is damaged or belongs to another row") from exc

    def holds(self, name: str) -> bool:
        """Report whether the key with this ID is available."""
        return name in self._ciphers


def _name(key: bytes) -> str:
    """Derive the public ID of a random key, so that a wrong key cannot keep the ID."""
    return hashlib.sha256(b"smartnotice data key:" + key).hexdigest()[:ID_LENGTH]


def key_id(sealed: bytes) -> str:
    """Return the ID of the key that sealed a value."""
    return sealed[:ID_LENGTH].decode("ascii", "replace")


def create_key_file(path: Path) -> None:
    """Write a new random key that only the current user can read on POSIX systems.

    Raise FileExistsError instead of replacing a file, because a lost key makes the
    data unreadable. A failed write leaves no file.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(KEY_BYTES)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii", newline="\n") as file:
            file.write(f"{_name(key)}:{base64.b64encode(key).decode()}\n")
            # Data sealed with this key can reach the disk soon after this call returns.
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        path.unlink(missing_ok=True)  # O_EXCL ensures that this call created the file.
        raise
