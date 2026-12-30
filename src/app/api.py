"""Serve the same-origin tracker UI and its versioned OpenAPI contract."""

import asyncio
import logging
import secrets
import sqlite3
from collections import deque
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from math import ceil
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from smartnotice.schemas import Annotation, Notice
from starlette.exceptions import HTTPException

from .accounts import (
    LOGIN_SECONDS,
    Accounts,
    LoginThrottle,
    login_required_from_env,
    normalize_username,
    token_hash,
)
from .bamibert import configured, extract_bamibert
from .clients import MAX_SESSIONS, ClientLimit, client_key
from .contracts import (
    Ack,
    Answer,
    Board,
    CalendarLink,
    Change,
    Edit,
    Error,
    ErrorCode,
    Login,
    LoginRequest,
    Merge,
    Option,
    ProfileField,
    SchoolNotice,
    SchoolSource,
    Seen,
    Session,
    SessionRequest,
    Snapshot,
    Source,
    Student,
    Submission,
)
from .decisions import Predictor, demo_decision, predictor_from_env
from .errors import (
    Busy,
    Conflict,
    InvalidCredentials,
    InvalidInput,
    LoginRequired,
    ModelInvalidOutput,
    ModelUnavailable,
    NotFound,
    RateLimited,
    SessionRequired,
    StorageUnavailable,
    TooManyAttempts,
    TrackerError,
    UnknownEvent,
)
from .extraction import Extractor, extract_demo, prepare_input, run_extractor
from .feeds import FEEDS
from .ical import calendar, has_dates, subscribed
from .questions import PROFILE_OPTIONS
from .settings import flag_from_env
from .store import Store, StoreFull
from .timeline import Timeline
from .web_feed import WebFeed

IDLE_SECONDS = 1800
REMOTE_IMPORTS_PER_HOUR = 12
REMOTE_IMPORTS_PER_CLIENT = 4
MAX_ACCOUNT_SESSIONS = 8
MAX_PASSWORD_CHECKS = 4  # Each check holds 16 MiB and a worker thread.
LOGIN_WAIT_SECONDS = 3
ADDRESS_ATTEMPTS = 100  # Per 15 minutes. A class can share one address.
HTTP_CODES: dict[int, ErrorCode] = {404: "not_found", 405: "method_not_allowed"}
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
CONTENT_POLICY = (
    "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
    "object-src 'none'"
)
API_REFERENCE = ("/docs", "/redoc")  # These pages load scripts from a CDN.
logger = logging.getLogger(__name__)
EventId = Annotated[str, PathParam(pattern="^[a-f0-9]{20}$")]
FeedToken = Annotated[str, PathParam(pattern="^[A-Za-z0-9_-]{32}$")]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]
ICS = {200: {"description": "iCalendar text", "content": {"text/calendar": {}}}}


@dataclass
class _Workspace:
    """Share one timeline, its lock and its claims between sessions.

    claims holds "import" while a notice is imported and "page" while a school page is
    read for this workspace.
    """

    tracker: Timeline
    lock: Lock = field(default_factory=Lock)
    claims: set[str] = field(default_factory=set)
    key_hash: str | None = None
    feed: str | None = None
    state: str | None = None  # The snapshot JSON last written to the store.


@dataclass
class _SessionState:
    workspace: _Workspace
    client: str
    login: str | None = None  # The login token hash when the service requires login.
    account: str | None = None
    touched: float = field(default_factory=monotonic)
    closed: bool = False

    @contextmanager
    def use(self) -> Iterator[_Workspace]:
        """Hold the workspace for one short read or update."""
        with self.workspace.lock:
            if self.closed:
                raise SessionRequired("Start a new session")
            yield self.workspace

    def expired(self) -> bool:
        """Report idleness. A session whose workspace imports or reads a page is in use."""
        return not self.workspace.claims and monotonic() - self.touched >= IDLE_SECONDS


def _hash(key: str) -> str:
    return sha256(key.encode()).hexdigest()


def _path(feed: str) -> str:
    return f"/calendar/{feed}.ics"


def _view(space: _Workspace) -> Board:
    path = _path(space.feed) if space.feed else None
    return space.tracker.board().model_copy(
        update={"calendar": path, "bamibert_available": configured()}
    )


def _origin(exc: BaseException) -> str:
    # Exception messages can quote submitted text, so name the type and location only.
    frame = exc.__traceback__
    while frame.tb_next:
        frame = frame.tb_next
    return f"{type(exc).__name__} at {frame.tb_frame.f_code.co_filename}:{frame.tb_lineno}"


def _failure(status: int, code: ErrorCode, detail: str, headers=None) -> JSONResponse:
    return JSONResponse(Error(code=code, detail=detail).model_dump(), status, headers)


def create_app(
    *,
    extract: Extractor = extract_demo,
    predict: Predictor = demo_decision,
    max_extractions: int = 2,
    store: Store | None = None,
    accounts: Accounts | None = None,
    require_login: bool = False,
    schools: WebFeed | None = None,
    clients: ClientLimit | None = None,
    api_reference: bool = False,
) -> FastAPI:
    """Build an isolated, single-process app with injectable model callables.

    Local and remote extraction each get max_extractions slots. Each workspace
    runs one import at a time. Further submissions receive a retryable error, which keeps worker
    threads available.
    Synthetic feeds always use the demo extractor.

    Without store, every workspace lives only in memory and saving reports
    storage_unavailable. With store, a user can save a workspace and subscribe to
    its calendar URL; sessions opened with the same key share one workspace.

    With accounts, users can log in and out. With require_login, every new session
    needs a login token and ends with that login. Calendar URLs stay readable
    without one, because calendar apps cannot send it. Logins are limited per
    username and client address, and open sessions per account.

    With schools, the app starts and stops the polling threads and lists the public
    notices. A feed starts once, so the app then supports a single lifespan. These
    notices reach neither the extractor nor a workspace unless a user submits the URL.

    clients bounds the sessions of each network address, by default with ClientLimit().

    api_reference serves the Swagger and ReDoc pages. They run scripts from a CDN on
    the dashboard's origin, so keep them off in a public deployment. /openapi.json is
    always served.
    """
    limit = clients or ClientLimit()
    if require_login and accounts is None:
        raise ValueError("SMARTNOTICE_REQUIRE_LOGIN needs accounts and SMARTNOTICE_DATA_KEY_FILE")
    sessions: dict[str, _SessionState] = {}
    saved: dict[str, _Workspace] = {}
    guard = Lock()
    local_slots = BoundedSemaphore(max_extractions)
    remote_slots = BoundedSemaphore(max_extractions)
    remote_calls: deque[tuple[float, str]] = deque()
    checks = asyncio.BoundedSemaphore(MAX_PASSWORD_CHECKS)
    throttle = LoginThrottle()
    addresses = LoginThrottle(attempts=ADDRESS_ATTEMPTS)

    def discard(token: str) -> None:
        # Callers hold guard. The flag stops requests that already found the state.
        state = sessions.pop(token, None)
        if state:
            state.closed = True

    def make_room(client: str, account: str | None, replaced: str | None) -> int:
        """Return the client's open sessions, or raise if no further one fits.

        The replaced session does not count. Callers hold guard.
        """
        others = [state for token, state in sessions.items() if token != replaced]
        opened = sum(state.client == client for state in others)
        limit.check(client, opened)
        if len(others) >= MAX_SESSIONS:
            raise Busy("Session capacity reached")
        if account and sum(state.account == account for state in others) >= MAX_ACCOUNT_SESSIONS:
            raise Busy("This account has too many open sessions. Close one first.")
        return opened

    def ended_logins() -> set[str]:
        # Collect the sessions first. A login issued after the file is read must not
        # look ended.
        with guard:
            logins = {state.login for state in sessions.values() if state.login}
        try:
            return accounts.ended(logins) if logins else set()
        except (sqlite3.Error, OSError) as exc:
            # Each request checks its own login, so these sessions stay protected.
            logger.warning("storage_unavailable: %s", _origin(exc))
            return set()

    def expire():
        ended = ended_logins()
        with guard:
            for key, state in list(sessions.items()):
                if state.expired() or state.login in ended:
                    discard(key)
            live = {id(state.workspace) for state in sessions.values()}
            for key_hash, space in list(saved.items()):
                if id(space) not in live:
                    del saved[key_hash]
            limit.purge()
        for storage in (store, accounts):
            try:
                if storage:
                    storage.purge()
            except (sqlite3.Error, OSError) as exc:
                # Expired rows are deleted on the next access; memory cleanup must continue.
                logger.warning("storage_unavailable: %s", _origin(exc))

    def publish(space: _Workspace) -> Board:
        """Save a changed workspace and return its board. Callers hold its lock.

        An unchanged workspace is not written, so it keeps its retention date.
        """
        if space.key_hash and store:
            state = space.tracker.snapshot().model_dump_json()
            if state != space.state:
                if store.save(space.key_hash, state):
                    space.state = state
                else:
                    space.key_hash = space.feed = space.state = None
        return _view(space)

    def reopen(key: str) -> _Workspace:
        key_hash = _hash(key)
        with guard:
            space = saved.get(key_hash)
        row = store.load(key_hash) if store else None
        if row is None:
            raise NotFound("Unknown or expired workspace key")
        if space is not None:
            return space
        feed, state = row
        tracker = Timeline.restore(Snapshot.model_validate_json(state), predict)
        return _Workspace(tracker, key_hash=key_hash, feed=feed, state=state)

    @contextmanager
    def claim(session: _SessionState, name: str, refusal: str) -> Iterator[None]:
        claims = session.workspace.claims
        with guard:
            if name in claims:
                raise Busy(refusal + " Retry when it finishes.")
            claims.add(name)
        try:
            yield
        finally:
            with guard:
                claims.discard(name)
                session.touched = monotonic()

    def one_import(session: _SessionState):
        # Claim before preparing the notice. Otherwise a later revision can commit
        # first, or a client retry can take a second extraction slot.
        return claim(session, "import", "This workspace is importing a notice.")

    def one_page(session: _SessionState):
        # Hold this claim until the page is committed. Otherwise an older copy of a page
        # can replace a newer one. Other notices need only the import claim meanwhile.
        return claim(session, "page", "This workspace is reading a school page.")

    def run_limited(notice: Notice, remote: bool, client: str) -> Annotation:
        slots = remote_slots if remote else local_slots
        if not slots.acquire(blocking=False):
            raise Busy("The extractor is busy. Retry shortly.")
        try:
            if remote:
                if not configured():
                    raise ModelUnavailable("BamiBERT is not configured on this server.")
                if len(notice.text) > 12000:
                    raise InvalidInput("Expected web text up to 12000 characters")
                with guard:
                    now = monotonic()
                    while remote_calls and remote_calls[0][0] <= now - 3600:
                        remote_calls.popleft()
                    if len(remote_calls) >= REMOTE_IMPORTS_PER_HOUR:
                        raise RateLimited(
                            "BamiBERT hourly limit reached.", ceil(remote_calls[0][0] + 3600 - now)
                        )
                    attempts = [at for at, owner in remote_calls if owner == client]
                    if len(attempts) >= REMOTE_IMPORTS_PER_CLIENT:
                        raise RateLimited(
                            "BamiBERT hourly limit for this client reached.",
                            ceil(attempts[0] + 3600 - now),
                        )
                    remote_calls.append((now, client))
            return run_extractor(extract_bamibert if remote else extract, notice)
        finally:
            slots.release()

    def import_notice(
        session: _SessionState,
        stream: str,
        notice: Notice,
        *,
        current: bool = False,
        remote: bool = False,
    ) -> Board:
        """Extract and commit a prepared notice. Callers hold the import claim."""
        with session.use() as space:
            if not space.tracker.accepts(stream, notice, current=current, remote=remote):
                return publish(space)  # A retry also repeats a failed save.
        annotation = run_limited(notice, remote, session.client)
        with session.use() as space:
            space.tracker.commit(stream, notice, annotation, remote=remote)
            return publish(space)

    async def cleanup():
        while True:
            await asyncio.sleep(30)
            await asyncio.to_thread(expire)

    @asynccontextmanager
    async def lifespan(app):
        worker = asyncio.create_task(cleanup())
        if schools:
            schools.start()
        try:
            yield
        finally:
            if schools:
                await asyncio.to_thread(schools.stop)
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            sessions.clear()
            saved.clear()

    app = FastAPI(
        title="SmartNotice",
        version="1.5.0",
        lifespan=lifespan,
        docs_url="/docs" if api_reference else None,
        redoc_url="/redoc" if api_reference else None,
        description="Academic task timeline. Default predictions use demo rules.",
        responses={
            code: {"model": Error} for code in (401, 404, 409, 413, 422, 429, 500, 502, 503)
        },
    )

    @app.middleware("http")
    async def private(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH"} and (
            not request.headers.get("content-length", "0").isdigit()
            or int(request.headers.get("content-length", "0")) > 750000
            or "transfer-encoding" in request.headers
        ):
            response = _failure(413, "too_large", "Send a bounded request under 750 KB")
        else:
            try:
                response = await call_next(request)
            except Exception as exc:
                logger.error("internal: %s", _origin(exc))
                response = _failure(500, "internal", "Unexpected service error")
        response.headers.update(HEADERS)
        if not (api_reference and request.url.path.startswith(API_REFERENCE)):
            response.headers["Content-Security-Policy"] = CONTENT_POLICY
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return await rejected(request, InvalidInput())

    @app.exception_handler(TrackerError)
    async def rejected(request, exc):
        if isinstance(exc, ModelInvalidOutput | ModelUnavailable):
            logger.warning("%s: %s", exc.code, _origin(exc.__cause__ or exc))
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return _failure(exc.status, exc.code, str(exc), headers)

    @app.exception_handler(sqlite3.Error)
    async def unsaved(request, exc):
        logger.warning("storage_unavailable: %s", _origin(exc))
        return await rejected(request, StorageUnavailable("Saving failed. Retry later."))

    @app.exception_handler(HTTPException)
    async def refused(request, exc):
        if exc.status_code == 400:  # FastAPI could not decode the JSON body.
            return await rejected(request, InvalidInput())
        code = HTTP_CODES.get(exc.status_code, "invalid_input")
        return _failure(exc.status_code, code, exc.detail, exc.headers)

    def current(credentials: Credentials) -> _SessionState:
        # Return without the session lock. A dependency holding it across requests
        # lets waiting requests occupy every worker thread its owner needs.
        token = credentials.credentials if credentials else ""
        with guard:
            state = sessions.get(token)
            if state is None or state.expired():
                discard(token)
                raise SessionRequired("Start a new session")
            state.touched = monotonic()
        # The account CLI runs in another process, so read the file on each request.
        if state.login and not accounts.owner(state.login):
            with guard:
                discard(token)
            raise LoginRequired("Log in again")
        return state

    Current = Annotated[_SessionState, Depends(current)]

    def logged_in(credentials: Credentials) -> tuple[str, str]:
        """Return the hash of a valid login token and its account ID."""
        login = token_hash(credentials.credentials) if credentials else ""
        account = accounts.owner(login) if accounts else None
        if account is None:
            raise LoginRequired("Log in first")
        return login, account

    @app.get("/health", tags=["service"])
    async def health() -> dict[str, str]:
        """Check service availability without touching a session."""
        return {"status": "ok"}

    @app.post("/v1/auth/login", tags=["account"], responses={429: {"model": Error}})
    async def login(data: LoginRequest, request: Request) -> Login:
        """Exchange a username and password for a login token.

        Send the token as the bearer credential of `POST /v1/sessions` and of logout.
        """
        if accounts is None:
            raise StorageUnavailable("Accounts are disabled")
        # Count the address before waiting, so one client cannot fill the queue.
        if seconds := addresses.wait(client_key(request.client.host if request.client else None)):
            raise TooManyAttempts(seconds)
        username = normalize_username(data.username)
        try:
            # Wait on the event loop. Waiting logins must not occupy the worker threads
            # that other requests need.
            async with asyncio.timeout(LOGIN_WAIT_SECONDS):
                await checks.acquire()
        except TimeoutError:
            raise Busy("Too many logins at once. Retry shortly.") from None
        try:
            if seconds := throttle.wait(username):
                raise TooManyAttempts(seconds)
            token = await run_in_threadpool(accounts.login, username, data.password)
        finally:
            checks.release()
        if token is None:
            raise InvalidCredentials("Wrong username or password")
        throttle.clear(username)
        return Login(token=token, expires_in=LOGIN_SECONDS)

    @app.post("/v1/auth/logout", status_code=204, tags=["account"])
    def logout(owner: Annotated[tuple[str, str], Depends(logged_in)]) -> Response:
        """End this login and the sessions opened with it; other logins continue."""
        login, _ = owner
        accounts.logout(login)
        with guard:
            for key, state in list(sessions.items()):
                if state.login == login:
                    discard(key)
        return Response(status_code=204)

    @app.get("/v1/sources", tags=["sources"])
    def list_sources() -> list[SchoolSource]:
        """List the school listings this server follows, or none when it follows no school."""
        return [
            SchoolSource(
                id=name,
                institution=source.institution,
                listing_url=source.listing_url,
                **asdict(schools.status(name)),
            )
            for name, source in (schools.sources if schools else {}).items()
        ]

    @app.get("/v1/sources/{source_id}/notices", tags=["sources"])
    def list_notices(source_id: str) -> list[SchoolNotice]:
        """List the notices of one followed source in the order of its listing."""
        if schools is None or source_id not in schools.sources:
            raise NotFound("Unknown source")
        return [
            SchoolNotice(
                id=item.stream,
                title=item.title,
                url=item.url,
                published=item.published,
                date_status=item.date_status,
                warnings=item.warnings,
                revision=item.revision,
                changed_at=item.changed_at,
                checked_at=item.checked_at,
                removed=item.removed,
            )
            for item in schools.notices(source_id)
        ]

    @app.post("/v1/sessions", status_code=201, tags=["session"])
    def start(options: SessionRequest, request: Request, credentials: Credentials) -> Session:
        """Create an empty or demo session, or reopen a saved workspace by its key.

        `replaces` names a session to close once the new one is open. A failed start
        keeps it. When the service requires login, send the login token as the bearer
        credential.
        """
        login, account = logged_in(credentials) if require_login else (None, None)
        expire()
        if options.key and options.demo:
            raise InvalidInput("Choose a demo or a saved workspace")
        client = client_key(request.client.host if request.client else None)
        with guard:
            limit.admit(client, make_room(client, account, options.replaces))
        token = secrets.token_urlsafe(32)
        try:
            space = reopen(options.key) if options.key else _Workspace(Timeline(predict))
            if options.demo:
                for source, feed in FEEDS.items():
                    space.tracker.replay(feed[0])
                    space.tracker.pending.extend([source] * (len(feed) - 1))
            with guard:
                make_room(client, account, options.replaces)
                if space.key_hash:
                    space = saved.setdefault(space.key_hash, space)
                sessions[token] = _SessionState(space, client, login, account)
                if options.replaces:
                    discard(options.replaces)
        except NotFound:
            raise  # Guessed keys count as starts.
        except Exception:
            with guard:
                limit.refund(client)
            raise
        return Session(token=token, idle_seconds=IDLE_SECONDS)

    @app.delete("/v1/session", status_code=204, tags=["session"])
    def close(credentials: Credentials, session: Current) -> Response:
        """Drop the current bearer session; a saved workspace stays on the server."""
        with guard:
            discard(credentials.credentials)
        return Response(status_code=204)

    @app.get("/v1/timeline", tags=["events"])
    def timeline(session: Current) -> Board:
        """List current tasks, change history and pending synthetic revisions."""
        with session.use() as space:
            return _view(space)

    @app.get("/v1/changes", tags=["events"])
    def changes(session: Current, after: Annotated[int, Query(ge=0)] = 0) -> list[Change]:
        """Return workspace transitions with sequence strictly greater than after."""
        with session.use() as space:
            return space.tracker.changes[after:]

    @app.post("/v1/notices", tags=["ingestion"])
    def ingest(data: Submission, session: Current) -> Board:
        """Process web text, a school page or a consent-referenced MIME snapshot idempotently."""
        if data.kind == "url":
            if schools is None:
                raise InvalidInput("This server follows no school site")
            with one_page(session):
                stream, notice = schools.read_page(data.url, session.client)
                with one_import(session):
                    return import_notice(session, stream, notice, current=True)
        with one_import(session):
            try:
                notice = prepare_input(data)
            except (ValueError, LookupError) as exc:
                raise InvalidInput from exc
            return import_notice(
                session, data.stream, notice, remote=data.kind == "web" and data.use_bamibert
            )

    @app.post("/v1/watchers/{source}/poll", tags=["ingestion"])
    def poll(source: Source, session: Current) -> Board:
        """Replay the next synthetic snapshot, if available, for this feed."""
        with session.use() as space:
            space.tracker.poll(source)
            return publish(space)

    @app.patch("/v1/events/{event_id}", tags=["events"])
    def edit(event_id: EventId, edit: Edit, session: Current) -> Board:
        """Change status or correct displayed dates at a known version."""
        with session.use() as space:
            space.tracker.edit(event_id, edit)
            return publish(space)

    @app.post("/v1/events/{event_id}/seen", tags=["events"])
    def seen(event_id: EventId, ack: Seen, session: Current) -> Board:
        """Clear alerts and optionally acknowledge the status warning for this version."""
        with session.use() as space:
            space.tracker.acknowledge(event_id, ack)
            return publish(space)

    @app.post("/v1/events/{event_id}/merge", tags=["events"])
    def merge(event_id: EventId, merge: Merge, session: Current) -> Board:
        """Fold the displayed event into the event it updates."""
        with session.use() as space:
            space.tracker.merge(event_id, merge)
            return publish(space)

    @app.post("/v1/events/{event_id}/separate", tags=["events"])
    def separate(event_id: EventId, ack: Ack, session: Current) -> Board:
        """Dismiss a merge suggestion and keep both events."""
        with session.use() as space:
            space.tracker.separate(event_id, ack)
            return publish(space)

    @app.get("/v1/events/{event_id}/calendar", tags=["calendar"], responses=ICS)
    def event_calendar(event_id: EventId, session: Current) -> Response:
        """Download one task's dates as an iCalendar file."""
        with session.use() as space:
            task = space.tracker.events.get(event_id)
        if task is None:
            raise UnknownEvent("Unknown event")
        if not has_dates(task):
            raise InvalidInput("This event has no date to export")
        return Response(
            calendar([task]),
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="smartnotice.ics"'},
        )

    @app.get("/v1/profile-options", tags=["applicability"])
    def profile_options() -> dict[ProfileField, list[Option]]:
        """List the values offered for each profile field except the admission year."""
        return PROFILE_OPTIONS

    @app.put("/v1/profile", tags=["applicability"])
    def profile(profile: Student, session: Current) -> Board:
        """Replace the workspace profile and recompute applicability."""
        with session.use() as space:
            space.tracker.replace_profile(profile)
            return publish(space)

    @app.post("/v1/events/{event_id}/answer", tags=["applicability"])
    def answer(event_id: EventId, answer: Answer, session: Current) -> Board:
        """Store a profile value and rescore every task, or decide this task only.

        `applies` takes yes, no or unsure for an unclear or already answered task.
        Other fields must match the pending question.
        """
        with session.use() as space:
            space.tracker.answer(event_id, answer)
            return publish(space)

    @app.post("/v1/calendar", status_code=201, tags=["calendar"])
    def save_calendar(session: Current) -> CalendarLink:
        """Save this workspace on the server and return its calendar path and key.

        The key appears only in this response. Keep it to reopen the workspace.
        """
        if store is None:
            raise StorageUnavailable("Saved calendars are disabled")
        with session.use() as space:
            if space.key_hash:
                raise Conflict("This workspace already has a calendar link")
            key, feed = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
            state = space.tracker.snapshot().model_dump_json()
            try:
                store.create(_hash(key), feed, state)
            except StoreFull:
                raise StorageUnavailable("Saved workspace capacity reached") from None
            space.key_hash, space.feed, space.state = _hash(key), feed, state
            with guard:
                saved[space.key_hash] = space
        return CalendarLink(path=_path(feed), key=key)

    @app.post("/v1/calendar/rotate", tags=["calendar"])
    def rotate_calendar(session: Current) -> CalendarLink:
        """Replace the calendar path; the previous subscription URL stops working."""
        with session.use() as space:
            if not (store and space.key_hash):
                raise Conflict("Save the workspace first")
            feed = secrets.token_urlsafe(24)
            if not store.rotate(space.key_hash, feed):
                raise Conflict("The saved workspace expired")
            space.feed = feed
        return CalendarLink(path=_path(feed))

    @app.delete("/v1/calendar", status_code=204, tags=["calendar"])
    def delete_calendar(session: Current) -> Response:
        """Delete the saved copy and calendar; this session keeps its data in memory."""
        with session.use() as space:
            if not (store and space.key_hash):
                raise Conflict("No saved workspace")
            store.delete(space.key_hash)
            with guard:
                saved.pop(space.key_hash, None)
            space.key_hash = space.feed = space.state = None
        return Response(status_code=204)

    @app.get("/calendar/{feed}.ics", tags=["calendar"], responses=ICS)
    def feed(feed: FeedToken) -> Response:
        """Serve the applicable dated tasks of a saved workspace to calendar apps.

        The path is a read-only secret, so the request needs no bearer token.
        """
        state = store.by_feed(feed) if store else None
        if state is None:
            raise NotFound("Unknown calendar")
        tasks = subscribed(Snapshot.model_validate_json(state).events)
        return Response(calendar(tasks), media_type="text/calendar; charset=utf-8")

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    return app


def __getattr__(name: str) -> FastAPI:
    """Build the configured `app` on first use, as in `uvicorn smartnotice.app.api:app`.

    Importing this module opens no operator file, so tests and tools can use
    `create_app` whatever the environment holds. Unsafe settings raise ValueError here.
    """
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()["app"] = service = create_app(
        predict=predictor_from_env(),
        store=Store.from_env(),
        accounts=Accounts.from_env(),
        schools=WebFeed.from_env(),
        clients=ClientLimit.from_env(),
        require_login=login_required_from_env(),
        api_reference=flag_from_env("SMARTNOTICE_API_REFERENCE"),
    )
    return service
