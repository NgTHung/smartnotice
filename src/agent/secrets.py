"""Keep the mailbox credential, stream key and pairing in the operating system's store."""

import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import keyring
from keyring.backend import KeyringBackend
from keyring.errors import KeyringError

from .errors import AgentError, NotPaired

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

    def mailbox(self) -> tuple[str, str]:
        """Return the address and app password, or raise AgentError without them."""
        with _store_errors():
            saved = self._backend.get_password(SERVICE, "mailbox")
        if saved is None:
            raise AgentError("The mailbox credential is missing. Disconnect and connect")
        values = json.loads(saved)
        return values["address"], values["password"]

    def save_mailbox(self, address: str, password: str) -> None:
        """Replace the saved mailbox credential."""
        with _store_errors():
            value = json.dumps({"address": address, "password": password})
            self._backend.set_password(SERVICE, "mailbox", value)

    def delete_mailbox(self) -> None:
        """Remove the mailbox credential and keep the stream key for a later connection."""
        with _store_errors():
            if self._backend.get_password(SERVICE, "mailbox") is not None:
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
