"""Limit the demos and the demo submissions of each network address."""

import logging
import math
from collections import Counter, deque
from collections.abc import Callable
from ipaddress import IPv6Address, ip_address, ip_network
from time import monotonic

from .errors import Busy, RateLimited
from .settings import whole_number_from_env

MAX_SESSIONS = 64
MAX_PENDING = 16  # Demo submissions in progress. Each occupies a worker thread.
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
    """Bound the open demos, the hourly demo starts and the submissions of each client.

    `submissions` bounds the notices extracted for all demos of a client in an hour, and
    `pending` the submissions in progress at the same time.

    People behind one router share an address, so the limits must leave room for a
    class on one network. Instances are not thread-safe.
    """

    def __init__(
        self,
        *,
        sessions: int = 32,
        starts: int = 600,
        submissions: int = 120,
        pending: int = 8,
        clock: Callable[[], float] = monotonic,
    ):
        self.sessions = sessions
        self.starts = starts
        self.submissions = submissions
        self.pending = pending
        self.clock = clock
        self.recent: dict[str, deque[float]] = {}
        self.submitted: dict[str, deque[float]] = {}
        self.unfinished: Counter[str] = Counter()
        self.warned: float | None = None

    @classmethod
    def from_env(cls) -> "ClientLimit":
        """Read the `SMARTNOTICE_CLIENT_` and `SMARTNOTICE_DEMO_` settings.

        Raise ValueError naming the variable that is out of range.
        """
        return cls(
            sessions=whole_number_from_env("SMARTNOTICE_CLIENT_SESSIONS", 32, MAX_SESSIONS),
            starts=whole_number_from_env("SMARTNOTICE_CLIENT_STARTS", 600, 10000),
            submissions=whole_number_from_env("SMARTNOTICE_DEMO_SUBMISSIONS", 120, 10000),
            pending=whole_number_from_env("SMARTNOTICE_DEMO_PENDING", 8, MAX_PENDING),
        )

    def check(self, client: str, opened: int) -> None:
        """Raise RateLimited if a client with this many open demos may not open another."""
        if opened >= self.sessions:
            self._refuse(client, "Too many open demos from this network", 60)

    def admit(self, client: str, opened: int) -> None:
        """Count one demo start, or raise RateLimited without counting it."""
        self.check(client, opened)
        self._count(self.recent, client, self.starts, "Too many new demos from this network")

    def begin(self, client: str) -> None:
        """Count one demo submission in progress until `finish`.

        Raise RateLimited above the limit of the client and Busy above MAX_PENDING.
        """
        if self.unfinished[client] >= self.pending:
            self._refuse(client, "Too many demo notices in progress from this network", 5)
        if self.unfinished.total() >= MAX_PENDING:
            raise Busy("Too many demo notices are in progress. Retry shortly.")
        self.unfinished[client] += 1

    def finish(self, client: str) -> None:
        """End one submission."""
        self.unfinished[client] -= 1
        if not self.unfinished[client]:
            del self.unfinished[client]

    def submit(self, client: str) -> None:
        """Count one extracted demo notice, or raise RateLimited without counting it."""
        detail = "Too many demo notices from this network"
        self._count(self.submitted, client, self.submissions, detail)

    def refund_submission(self, client: str) -> None:
        """Take back the latest extraction, which the service was too busy to process."""
        if recent := self.submitted.get(client):
            recent.pop()

    def _count(
        self, times: dict[str, deque[float]], client: str, allowed: int, detail: str
    ) -> None:
        now = self.clock()
        recent = times.setdefault(client, deque())
        while recent and now - recent[0] >= WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= allowed:
            self._refuse(client, detail, math.ceil(WINDOW_SECONDS - (now - recent[0])))
        recent.append(now)

    def refund(self, client: str) -> None:
        """Take back the latest start, which the service could not complete."""
        recent = self.recent.get(client)
        if recent:
            recent.pop()

    def purge(self) -> None:
        """Forget clients without a start or extraction in the last hour."""
        now = self.clock()
        for times in (self.recent, self.submitted):
            for client, recent in list(times.items()):
                if not recent or now - recent[-1] >= WINDOW_SECONDS:
                    del times[client]

    def _refuse(self, client: str, detail: str, retry_after: int) -> None:
        now = self.clock()
        # Once an hour is enough: repeated refusals would push other entries out of the log.
        due = self.warned is None or now - self.warned >= WINDOW_SECONDS
        if due and _is_private(client):
            self.warned = now
            logger.warning(
                "rate_limited: the client address is private. Behind a proxy, name the proxy "
                "in FORWARDED_ALLOW_IPS, or all users share one limit."
            )
        raise RateLimited(detail + ". Retry later.", retry_after)
