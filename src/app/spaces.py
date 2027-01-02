"""Hold demo workspaces in memory and load account workspaces from encrypted storage."""

import logging
import secrets
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import date
from threading import Lock
from time import monotonic

from .bamibert import configured_hosts, text_limit
from .clients import MAX_SESSIONS, ClientLimit
from .contracts import Board, Snapshot
from .decisions import Predictor
from .errors import (
    AgentRevoked,
    Busy,
    Conflict,
    LoginRequired,
    SessionRequired,
    WorkspaceRequired,
    origin,
)
from .feeds import FEEDS
from .timeline import Timeline
from .workspaces import AccountWorkspaces

IDLE_SECONDS = 1800
MAIL_UPLOADS_PER_HOUR = 120
CACHE_SECONDS = 300  # An idle account timeline is read from storage again after this time.
DEMO_PREFIX = "demo-"  # Distinguishes an ended demo from an ended login.
# Lowercase letters and digits without 0, 1, l and o, which are easy to confuse.
CODE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
CODE_LENGTH = 16  # 80 random bits, because the calendar path is its only protection.
SUFFIX_ALPHABET = "abcdefghijkmnpqrstuvwxyz"
SUFFIX_LENGTH = 3  # Separates equal names. It does not make a guessable name safe.
logger = logging.getLogger(__name__)


def random_code(alphabet: str, length: int) -> str:
    """Return random characters from the alphabet."""
    return "".join(secrets.choice(alphabet) for _ in range(length))


def calendar_path(token: str) -> str:
    """Return the path under which calendar apps read the workspace with this token."""
    return f"/calendar/{token}.ics"


@dataclass
class Workspace:
    """Hold one timeline in memory with its lock and claims.

    A demo has a client address and no account. An account workspace keeps the snapshot
    JSON last written to storage in `state`. A closed workspace accepts no further use.
    `claims` holds "import" while a notice is imported, "page" while a school page is
    read and "checklist" while a checklist is written for this workspace.
    """

    tracker: Timeline
    client: str | None = None
    account: str | None = None
    calendar: str | None = None
    state: str = ""
    lock: Lock = field(default_factory=Lock)
    claims: set[str] = field(default_factory=set)
    closed: bool = False
    touched: float = field(default_factory=monotonic)

    @contextmanager
    def use(self) -> Iterator[Timeline]:
        """Hold the workspace for one short read or update.

        Raise SessionRequired for a closed demo and WorkspaceRequired for a deleted
        account workspace.
        """
        with self.lock:
            if self.closed:
                raise WorkspaceRequired() if self.account else SessionRequired("Open a new demo")
            yield self.tracker

    def view(self, changed: Sequence[str] = ()) -> Board:
        """Return the board with the calendar path and the IDs of tasks just changed.

        Callers hold the lock.
        """
        path = calendar_path(self.calendar) if self.calendar else None
        hosts = configured_hosts()
        return self.tracker.board().model_copy(
            update={
                "bamibert_available": bool(hosts),
                "bamibert_hosts": hosts,
                "bamibert_text_limit": text_limit(),
                "calendar": path,
                "changed": list(changed),
            }
        )

    def idle(self, seconds: float) -> bool:
        """Report idleness. A workspace with a claim is in use."""
        return not self.claims and monotonic() - self.touched >= seconds


class Spaces:
    """Find the workspace of a demo token or an account.

    All logins of one account share one `Workspace`, so this class supports a single
    process. Without storage, only demos are available.
    """

    def __init__(
        self, predict: Predictor, limit: ClientLimit, storage: AccountWorkspaces | None = None
    ) -> None:
        self.predict = predict
        self.limit = limit
        self.mail_limit = ClientLimit(submissions=MAIL_UPLOADS_PER_HOUR, clock=limit.clock)
        self.storage = storage
        self._demos: dict[str, Workspace] = {}
        self._owned: dict[str, Workspace] = {}
        self._guard = Lock()  # Protects both dicts, the limit and the import claims.
        # Without this order, a slow read could cache a workspace deleted meanwhile.
        self._loading = Lock()

    def open_demo(self, client: str, *, empty: bool = False, replaces: str | None = None) -> str:
        """Return the token of a new demo, with synthetic notices unless it is empty.

        `replaces` names a demo to close once the new one is open. It does not count
        toward the limits, and a failed start keeps it. Raise RateLimited or Busy when a
        limit is reached.
        """
        with self._guard:
            self.limit.admit(client, self._make_room(client, replaces))
        token = DEMO_PREFIX + secrets.token_urlsafe(32)
        try:
            space = Workspace(Timeline(self.predict), client=client)
            if not empty:
                for source, feed in FEEDS.items():
                    space.tracker.replay(feed[0])
                    space.tracker.pending.extend([source] * (len(feed) - 1))
            with self._guard:
                self._make_room(client, replaces)
                self._demos[token] = space
                self._discard(replaces)
        except Exception:
            with self._guard:
                self.limit.refund(client)
            raise
        return token

    def _make_room(self, client: str, replaced: str | None) -> int:
        """Return the client's other open demos, or raise if no further one fits."""
        others = [space for token, space in self._demos.items() if token != replaced]
        opened = sum(space.client == client for space in others)
        self.limit.check(client, opened)
        if len(others) >= MAX_SESSIONS:
            raise Busy("Demo capacity reached")
        return opened

    def _discard(self, token: str | None) -> None:
        # Callers hold the guard. The flag stops requests that already found the demo.
        space = self._demos.pop(token, None)
        if space:
            space.closed = True

    def demo(self, token: str) -> Workspace:
        """Return an open demo, or raise SessionRequired."""
        with self._guard:
            space = self._demos.get(token)
            if space is None or space.idle(IDLE_SECONDS):
                self._discard(token)
                raise SessionRequired("Open a new demo")
            space.touched = monotonic()
            return space

    def close_demo(self, token: str) -> None:
        """Discard a demo and its data."""
        self.demo(token)
        with self._guard:
            self._discard(token)

    def _cached(self, account: str) -> Workspace | None:
        with self._guard:
            space = self._owned.get(account)
            if space:
                space.touched = monotonic()
            return space

    def owned(self, account: str) -> Workspace:
        """Return the account's workspace, or raise WorkspaceRequired if it has none."""
        with self._loading:
            if self.storage.ends(account) is None:
                self.forget(account)
                raise WorkspaceRequired()
            if space := self._cached(account):
                return space
            state = self.storage.load(account)
            if state is None:
                raise WorkspaceRequired()
            space = Workspace(
                self._restore(state),
                account=account,
                calendar=self.storage.calendar(account),
                state=state,
            )
            with self._guard:
                self._owned[account] = space
            return space

    def _restore(self, state: str) -> Timeline:
        return Timeline.restore(Snapshot.model_validate_json(state), self.predict)

    def create(self, account: str, terms_version: int) -> Workspace:
        """Store an empty workspace after the user accepted the storage notice.

        An existing workspace records the new acceptance and keeps its contents.
        """
        with self._loading:
            if not self.storage.accept_terms(account, terms_version):
                self.forget(account)
                state = Timeline(self.predict).snapshot().model_dump_json()
                try:
                    self.storage.create(account, state, terms_version)
                except ValueError:  # The operator deleted the account in the meantime.
                    raise LoginRequired("Log in first") from None
        return self.owned(account)

    def delete(self, account: str) -> None:
        """Delete the account's stored workspace. A running import can no longer save."""
        with self._loading:
            self.forget(account)
            self.storage.delete(account)

    def forget(self, account: str) -> None:
        """Close the copy in memory after waiting for its current use."""
        with self._guard:
            space = self._owned.pop(account, None)
        if space:
            with space.lock:
                space.closed = True

    def publish(
        self, space: Workspace, changed: Sequence[str] = (), *, agent_id: str | None = None
    ) -> Board:
        """Save a changed account workspace and return its board. Callers hold its lock.

        `changed` names the tasks that a submitted notice changed. A failed save raises
        and restores the stored version, so memory never shows a change that a restart
        would lose.
        """
        if space.account:
            state = space.tracker.snapshot().model_dump_json()
            if state != space.state:
                try:
                    saved = self.storage.save(space.account, state, agent_id)
                except Exception:
                    space.tracker = self._restore(space.state)
                    raise
                if not saved:
                    if agent_id is not None:
                        space.tracker = self._restore(space.state)
                        raise AgentRevoked("Pair this computer again")
                    self._lost(space)
                space.state = state
        return space.view(changed)

    def prune(self, today: date) -> None:
        """Delete the ended tasks of every account. An unreadable workspace is skipped.

        Read one workspace at a time and do not cache it, because the others are idle.
        Raise the storage error if the accounts cannot be listed.
        """
        for account in self.storage.accounts() if self.storage else ():
            try:
                self._prune(account, today)
            except (sqlite3.Error, OSError, ValueError, WorkspaceRequired) as exc:
                log_storage_failure(exc)

    def _prune(self, account: str, today: date) -> None:
        with self._loading:  # No request can load the workspace meanwhile.
            space = self._cached(account)  # It then stays cached until it is saved.
            if space is None:
                state = self.storage.load(account)
                tracker = self._restore(state) if state else None
                if tracker and tracker.prune(today):
                    self.storage.save(account, tracker.snapshot().model_dump_json())
                return
        with space.lock:
            if not space.closed and space.tracker.prune(today):
                self.publish(space)

    def _lost(self, space: Workspace) -> None:
        """Close a workspace whose row another process deleted, and raise."""
        space.closed = True
        with self._guard:
            if self._owned.get(space.account) is space:
                del self._owned[space.account]
        raise WorkspaceRequired()

    def set_calendar(self, space: Workspace, *, replace: bool) -> str:
        """Create or replace the calendar token and return its path.

        Raise Conflict for a demo, for a second link and for a replacement without one.
        """
        with space.use():
            if space.account and bool(space.calendar) != replace:
                raise Conflict("Create a link first" if replace else "A calendar link exists")
            return self._store_calendar(space, random_code(CODE_ALPHABET, CODE_LENGTH))

    def name_calendar(self, space: Workspace, name: str) -> str:
        """Create or replace the calendar token with a chosen name and return its path.

        Three random letters follow the name. The current name keeps its letters, so a
        repeated request cannot disable the link that the first one created. Raise Conflict
        for a demo, or if another account has the same name and letters.
        """
        with space.use():
            if space.calendar and space.calendar[:-SUFFIX_LENGTH] == f"{name}-":
                return calendar_path(space.calendar)
            suffix = random_code(SUFFIX_ALPHABET, SUFFIX_LENGTH)
            return self._store_calendar(space, f"{name}-{suffix}")

    def _store_calendar(self, space: Workspace, token: str) -> str:
        if space.account is None:
            raise Conflict("Log in to get a calendar link")
        try:
            stored = self.storage.set_calendar(space.account, token)
        except sqlite3.IntegrityError:  # The token hash is unique in the database.
            raise Conflict("This link is taken. Try again or choose another name.") from None
        if not stored:
            self._lost(space)
        space.calendar = token
        return calendar_path(token)

    def remove_calendar(self, space: Workspace) -> None:
        """Disable the calendar link. Raise Conflict without one."""
        with space.use():
            if not space.calendar:
                raise Conflict("No calendar link")
            self.storage.set_calendar(space.account, None)
            space.calendar = None

    def adopt(self, space: Workspace, state: str, calendar: str) -> Board:
        """Move a snapshot and its calendar token into an account workspace without tasks.

        The profile of the account wins, and the snapshot fills its empty fields. Raise
        Conflict if the workspace has a history or a calendar link, because the old link
        would silently replace the new one.
        """
        with space.use() as tracker:
            if tracker.changes:
                raise Conflict("Only a timeline without tasks can take over a saved one")
            if space.calendar:
                raise Conflict("Remove the calendar link first. The saved timeline has its own.")
            restored = self._restore(state)
            restored.succeed(tracker)
            state = restored.snapshot().model_dump_json()
            if not self.storage.replace(space.account, state, calendar):
                self._lost(space)
            space.tracker, space.state, space.calendar = restored, state, calendar
            return space.view()

    @contextmanager
    def one_submission(self, space: Workspace) -> Iterator[None]:
        """Hold a place for one submission of a demo; an account has no such limit.

        Raise RateLimited or Busy when too many are in progress.
        """
        if space.client is None:
            yield
            return
        with self._guard:
            self.limit.begin(space.client)
        try:
            yield
        finally:
            with self._guard:
                self.limit.finish(space.client)

    @contextmanager
    def one_extraction(self, space: Workspace) -> Iterator[None]:
        """Count one extracted notice of a demo toward its hourly limit, or raise RateLimited.

        A repeated notice is not extracted, so a watcher can send its folder again. An
        extraction that ends with Busy does not count, because no work was done for it.
        """
        if space.client is None:
            yield
            return
        with self._guard:
            self.limit.submit(space.client)
        try:
            yield
        except Busy:
            with self._guard:
                self.limit.refund_submission(space.client)
            raise

    @contextmanager
    def _claim(self, space: Workspace, name: str, refusal: str) -> Iterator[None]:
        with self._guard:
            if name in space.claims:
                raise Busy(refusal + " Retry when it finishes.")
            space.claims.add(name)
        try:
            yield
        finally:
            with self._guard:
                space.claims.discard(name)
                space.touched = monotonic()

    def admit_mail(self, account: str) -> None:
        """Count an upload against its account's rolling hourly limit or raise RateLimited."""
        with self._guard:
            self.mail_limit.submit(account, "Too many mail uploads for this account")

    def one_import(self, space: Workspace) -> AbstractContextManager[None]:
        """Claim the workspace for one import, or raise Busy.

        Claim before preparing the notice. Otherwise a later revision can commit first,
        or a client retry can take a second extraction slot.
        """
        return self._claim(space, "import", "This workspace is importing a notice.")

    def one_page(self, space: Workspace) -> AbstractContextManager[None]:
        """Claim the workspace for one school page, or raise Busy.

        Hold this claim until the page is committed. Otherwise an older copy of a page can
        replace a newer one. Other notices need only the import claim meanwhile.
        """
        return self._claim(space, "page", "This workspace is reading a school page.")

    def one_checklist(self, space: Workspace) -> AbstractContextManager[None]:
        """Claim the workspace for one checklist, or raise Busy.

        Imports and edits stay possible meanwhile. They change the version, so the
        finished checklist is refused.
        """
        return self._claim(space, "checklist", "This workspace is waiting for a checklist.")

    def expire(self) -> None:
        """Discard idle demos and drop idle account workspaces from memory."""
        with self._guard:
            for token, space in list(self._demos.items()):
                if space.idle(IDLE_SECONDS):
                    self._discard(token)
            for account, space in list(self._owned.items()):
                if space.idle(CACHE_SECONDS) and space.lock.acquire(blocking=False):
                    try:
                        space.closed = True
                        del self._owned[account]
                    finally:
                        space.lock.release()
            self.limit.purge()
            self.mail_limit.purge()

    def clear(self) -> None:
        """Forget everything in memory at shutdown."""
        with self._guard:
            self._demos.clear()
            self._owned.clear()


def log_storage_failure(exc: Exception) -> None:
    """Record a storage failure without its message."""
    logger.warning("storage_unavailable: %s", origin(exc))
