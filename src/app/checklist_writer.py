"""Ask an OpenAI-compatible service for checklists within call, hour and day limits."""

import logging
import math
import os
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit

import httpx
from smartnotice.labeling.providers import FEATHERLESS_URL, chat_completion

from .checklist import (
    PROMPT_VERSION,
    ChecklistDraft,
    ChecklistRequest,
    build_messages,
    parse_draft,
)
from .errors import Busy, ModelInvalidOutput, ModelUnavailable, RateLimited
from .settings import whole_number_from_env

DAILY = 200
HOURLY = 20
MAX_CALLS = 2  # Provider calls at once. Each occupies a worker thread.
MAX_CACHED = 500
MAX_TOKENS = 4096
MAX_PAUSE = 3600
TIMEOUT_SECONDS = 45  # For each wait for data, and for an answer that keeps arriving.
REJECTED_SECONDS = 600  # A notice whose answers were defective is not requested again so soon.
HOUR, DAY = 3600, 24 * 3600
logger = logging.getLogger(__name__)


def _pause(response: httpx.Response) -> int | None:
    """Return the seconds that the provider asks to wait, if they are a usable number."""
    value = response.headers.get("Retry-After", "")
    if value.isdecimal() and len(value) < 5 and 1 <= int(value) <= MAX_PAUSE:
        return int(value)
    return None


def _invalid(wait: float) -> ModelInvalidOutput:
    return ModelInvalidOutput("The model returned an invalid result", math.ceil(wait))


class ChecklistWriter:
    """Turn requests into checked drafts and share each result between accounts.

    `daily` bounds the provider calls of the whole service in one UTC day, and `hourly`
    the new checklists of one account. A result in memory counts toward neither, and nor
    does a notice whose answers were rejected in the last REJECTED_SECONDS. The limits and
    results are lost at a restart. Instances are thread-safe and own `client`,
    which must follow no redirects, because a redirect would forward the notice.
    """

    def __init__(
        self,
        client: httpx.Client,
        *,
        model: str,
        key: str,
        base_url: str = FEATHERLESS_URL,
        daily: int = DAILY,
        hourly: int = HOURLY,
        clock: Callable[[], float] = time.time,
    ):
        self.client = client
        self.model = model
        self.base_url = base_url
        self.daily = daily
        self.hourly = hourly
        self.clock = clock
        self._key = key
        self._slots = BoundedSemaphore(MAX_CALLS)
        self._lock = Lock()  # Protects the fields below.
        self._drafts: OrderedDict[str, ChecklistDraft] = OrderedDict()
        self._rejected: dict[str, float] = {}  # When each rejected request may be sent again.
        self._recent: dict[str, deque[float]] = {}
        self._day, self._calls = 0, 0

    @classmethod
    def from_env(cls) -> "ChecklistWriter | None":
        """Read the `SMARTNOTICE_CHECKLIST_` settings, or return None without a model.

        Raise ValueError naming the variable, but not its value, when the key is missing
        or unusable, the URL is not a plain HTTPS address, or the limit is out of range.
        """
        model = os.environ.get("SMARTNOTICE_CHECKLIST_MODEL", "").strip()
        if not model:
            return None
        key = os.environ.get("SMARTNOTICE_CHECKLIST_KEY", "").strip()
        if not (key.isascii() and key.isprintable() and key and " " not in key):
            raise ValueError("SMARTNOTICE_CHECKLIST_KEY must hold the key of the provider")
        url = os.environ.get("SMARTNOTICE_CHECKLIST_URL", "").strip() or FEATHERLESS_URL
        try:
            parsed = urlsplit(url)
            usable = parsed.scheme == "https" and bool(parsed.hostname) and httpx.URL(url)
        except (ValueError, httpx.InvalidURL):
            usable = False
        if not usable or set("@?#") & set(url):
            raise ValueError(
                "SMARTNOTICE_CHECKLIST_URL must be an HTTPS address without credentials or query"
            )
        daily = whole_number_from_env("SMARTNOTICE_CHECKLIST_DAILY", DAILY, 100000)
        client = httpx.Client(timeout=TIMEOUT_SECONDS)
        return cls(client, model=model, key=key, base_url=url.rstrip("/"), daily=daily)

    def close(self) -> None:
        """Close the HTTP client."""
        self.client.close()

    def write(self, account: str, request: ChecklistRequest) -> ChecklistDraft:
        """Return the checklist of a request, from memory or from the provider.

        An answer that fails the checks is requested once more, unless the day has no
        call left. Raise Busy when two calls are running, RateLimited above a limit,
        ModelUnavailable when the provider fails and ModelInvalidOutput for a second
        defective answer. The same request then raises ModelInvalidOutput without a call
        for REJECTED_SECONDS, whichever account sends it.
        """
        messages = build_messages(request)
        name = sha256(repr((self.model, PROMPT_VERSION, messages)).encode()).hexdigest()
        with self._lock:
            if draft := self._drafts.get(name):
                self._drafts.move_to_end(name)
                return draft
            now = self.clock()
            self._rejected = {n: end for n, end in self._rejected.items() if end > now}
            if name in self._rejected:
                raise _invalid(self._rejected[name] - now)
        with self._slot():
            self._admit(account)
            try:
                draft = self._ask(messages, request)
            except ValueError:
                if not self._count_call():
                    raise self._reject(name) from None
                try:
                    draft = self._ask(messages, request)
                except ValueError as exc:
                    raise self._reject(name) from exc
        with self._lock:
            self._drafts[name] = draft
            while len(self._drafts) > MAX_CACHED:
                self._drafts.popitem(last=False)
        return draft

    def _reject(self, name: str) -> ModelInvalidOutput:
        """Remember that a request got defective answers, and return the error to raise."""
        with self._lock:
            self._rejected[name] = self.clock() + REJECTED_SECONDS
        return _invalid(REJECTED_SECONDS)

    @contextmanager
    def _slot(self) -> Iterator[None]:
        if not self._slots.acquire(blocking=False):
            raise Busy("Too many checklists are being written. Retry shortly.")
        try:
            yield
        finally:
            self._slots.release()

    def _ask(self, messages: list[dict[str, str]], request: ChecklistRequest) -> ChecklistDraft:
        """Make one call. Raise ValueError for a defective answer."""
        try:
            content = chat_completion(
                self.client,
                base_url=self.base_url,
                key=self._key,
                model=self.model,
                messages=messages,
                max_tokens=MAX_TOKENS,
                seconds=TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            pause = None
            if isinstance(exc, httpx.HTTPStatusError):
                pause = _pause(exc.response)
                logger.warning("checklist: the provider answered %d", exc.response.status_code)
            else:
                logger.warning("checklist: the provider call failed: %s", type(exc).__name__)
            detail = "The question service is unavailable. Retry later."
            raise ModelUnavailable(detail, pause) from exc
        try:
            return parse_draft(content, request)
        except ValueError as exc:
            logger.warning("checklist: rejected an answer: %s", exc)
            raise

    def _admit(self, account: str) -> None:
        """Count a new checklist and its first call, or raise RateLimited."""
        with self._lock:
            now = self.clock()
            for name, times in list(self._recent.items()):
                while times and now - times[0] >= HOUR:
                    times.popleft()
                if not times:
                    del self._recent[name]
            recent = self._recent.get(account, deque())
            if len(recent) >= self.hourly:
                wait = math.ceil(HOUR - (now - recent[0]))
                raise RateLimited("Too many new checklists. Retry later.", wait)
            if not self._take(now):
                wait = math.ceil(DAY - now % DAY)
                raise RateLimited("The service wrote its last checklist for today.", wait)
            recent.append(now)
            self._recent[account] = recent

    def _count_call(self) -> bool:
        with self._lock:
            return self._take(self.clock())

    def _take(self, now: float) -> bool:
        """Count one call of the current day unless it has none left. Callers hold the lock."""
        day = int(now // DAY)
        if day != self._day:
            self._day, self._calls = day, 0
        if self._calls >= self.daily:
            return False
        self._calls += 1
        return True
