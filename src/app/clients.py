"""Limit how many sessions one network address can hold and start."""

import logging
import math
import os
from collections import deque
from collections.abc import Callable
from ipaddress import IPv6Address, ip_address, ip_network
from time import monotonic

from .errors import RateLimited

MAX_SESSIONS = 64
WINDOW_SECONDS = 3600
logger = logging.getLogger(__name__)


def client_key(host: str | None) -> str:
    """Return the limit key of an address, or the host itself if it is no address.

    IPv6 addresses share a key per /64 network, because one subscriber controls all of it.
    """
    try:
        address = ip_address(host or "")
    except ValueError:
        return host or "unknown"
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is None:
            return str(ip_network((address.packed, 64), strict=False))
        address = address.ipv4_mapped
    return str(address)


def _is_private(key: str) -> bool:
    try:
        return ip_network(key).is_private
    except ValueError:
        return False


class ClientLimit:
    """Bound the open sessions and the hourly session starts of each client.

    People behind one router share an address, so sessions must leave room for a
    class on one network. Each saved workspace needs a session, so starts also
    bounds how fast one client can fill the store. Instances are not thread-safe.
    """

    def __init__(
        self, *, sessions: int = 32, starts: int = 120, clock: Callable[[], float] = monotonic
    ):
        self.sessions = sessions
        self.starts = starts
        self.clock = clock
        self.recent: dict[str, deque[float]] = {}

    @classmethod
    def from_env(cls) -> "ClientLimit":
        """Read `SMARTNOTICE_CLIENT_SESSIONS`, or raise ValueError naming the variable."""
        value = os.environ.get("SMARTNOTICE_CLIENT_SESSIONS", "").strip() or "32"
        if not (value.isdecimal() and 1 <= int(value) <= MAX_SESSIONS):
            raise ValueError(
                f"SMARTNOTICE_CLIENT_SESSIONS must be a whole number from 1 to {MAX_SESSIONS}"
            )
        return cls(sessions=int(value))

    def check(self, client: str, opened: int) -> None:
        """Raise RateLimited if a client with this many open sessions may not open another."""
        if opened >= self.sessions:
            self._refuse(client, "Too many open sessions from this network", 60)

    def admit(self, client: str, opened: int) -> None:
        """Count one session start, or raise RateLimited without counting it."""
        self.check(client, opened)
        now = self.clock()
        recent = self.recent.setdefault(client, deque())
        while recent and now - recent[0] >= WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= self.starts:
            wait = math.ceil(WINDOW_SECONDS - (now - recent[0]))
            self._refuse(client, "Too many new sessions from this network", wait)
        recent.append(now)

    def purge(self) -> None:
        """Forget clients without a start in the last hour."""
        now = self.clock()
        for client, recent in list(self.recent.items()):
            if not recent or now - recent[-1] >= WINDOW_SECONDS:
                del self.recent[client]

    def _refuse(self, client: str, detail: str, retry_after: int) -> None:
        if _is_private(client):
            logger.warning(
                "rate_limited: the client address is private. Behind a proxy, name the proxy "
                "in FORWARDED_ALLOW_IPS, or all users share one limit."
            )
        raise RateLimited(detail + ". Retry later.", retry_after)
