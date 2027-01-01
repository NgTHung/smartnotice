"""Keep the mailbox credential, stream key and pairing in the operating system's store."""

import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import keyring
from keyring.backend import KeyringBackend
from keyring.errors import KeyringError

from .errors import AgentError, NotPaired
from .state import RECONNECT

SERVICE = "smartnotice-agent"
SYSTEM_BACKENDS = {
    "keyring.backends.Windows",
    "keyring.backends.macOS",
    "keyring.backends.SecretService",
    "keyring.backends.libsecret",
    "keyring.backends.kwallet",
}


def system_backend(backend: KeyringBackend | None = None) -> KeyringBackend:
    """Return an operating system store and refuse any other keyring backend.

    Keyring plugins can write secrets to a plain file, so unknown ones raise AgentError.
    """
    backend = backend or keyring.get_keyring()
    # The chainer combines several stores; use the first one from the system.
    for candidate in getattr(backend, "backends", [backend]):
        if type(candidate).__module__ in SYSTEM_BACKENDS:
            return candidate
    raise AgentError("The agent needs the credential store of the operating system")


@contextmanager
def _store_errors() -> Iterator[None]:
    try:
        yield
    except KeyringError:
        raise AgentError("The credential store is locked or unavailable") from None


class SecretStore:
    """Read and write the agent's secrets in one credential store."""

    def __init__(self, backend: KeyringBackend):
        self._backend = backend

    def stream_key(self) -> bytes:
        """Return this computer's key and create it at first use."""
        with _store_errors():
            saved = self._backend.get_password(SERVICE, "stream-key")
            if saved is None:
                saved = secrets.token_hex(32)
                self._backend.set_password(SERVICE, "stream-key", saved)
        return bytes.fromhex(saved)

    def _mailbox(self) -> dict[str, str] | None:
        with _store_errors():
            saved = self._backend.get_password(SERVICE, "mailbox")
        if saved is None:
            return None
        try:
            values = json.loads(saved)
            if (
                isinstance(values, dict)
                and all(
                    isinstance(values.get(key), str) and values[key]
                    for key in ("address", "password")
                )
                and (
                    "connection_id" not in values
                    or (isinstance(values["connection_id"], str) and values["connection_id"])
                )
            ):
                return values
        except ValueError:
            pass
        return None

    def mailbox(self, connection_id: str) -> tuple[str, str]:
        """Return the Gmail credential for this connection, or raise a safe AgentError."""
        values = self._mailbox()
        if not values or values.get("connection_id") != connection_id:
            raise AgentError(RECONNECT)
        return values["address"], values["password"]

    def save_mailbox(self, address: str, password: str, connection_id: str) -> None:
        """Replace the saved Gmail credential and bind it to the specified connection."""
        with _store_errors():
            value = json.dumps(
                {"address": address, "password": password, "connection_id": connection_id}
            )
            self._backend.set_password(SERVICE, "mailbox", value)

    def delete_mailbox(self, connection_id: str | None) -> None:
        """Remove only the matching Gmail credential, including a matching legacy entry."""
        values = self._mailbox()
        if values and values.get("connection_id") == connection_id:
            with _store_errors():
                self._backend.delete_password(SERVICE, "mailbox")

    def service(self) -> tuple[str, str]:
        """Return the saved address and token, or raise NotPaired if absent."""
        with _store_errors():
            saved = self._backend.get_password(SERVICE, "service")
        if saved is None:
            raise NotPaired("No service is paired. Run `smartnotice agent pair`")
        try:
            values = json.loads(saved)
            url, token = values["url"], values["token"]
            if isinstance(url, str) and url and isinstance(token, str) and token:
                return url, token
        except (ValueError, TypeError, KeyError):
            pass
        raise AgentError("The service pairing is damaged. Run `smartnotice agent pair`")

    def save_service(self, url: str, token: str) -> None:
        """Replace the service address and token in one credential entry."""
        with _store_errors():
            value = json.dumps({"url": url, "token": token})
            self._backend.set_password(SERVICE, "service", value)

    def delete_service(self) -> None:
        """Remove the service pairing if it exists."""
        with _store_errors():
            if self._backend.get_password(SERVICE, "service") is not None:
                self._backend.delete_password(SERVICE, "service")
