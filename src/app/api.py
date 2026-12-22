"""Serve the same-origin tracker UI and its versioned OpenAPI contract."""

import asyncio
import logging
import secrets
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from smartnotice.schemas import Annotation, Notice
from starlette.exceptions import HTTPException

from .contracts import (
    Answer,
    Board,
    Change,
    Edit,
    Error,
    ErrorCode,
    NoticeInput,
    Session,
    SessionRequest,
    Source,
    Student,
)
from .decisions import Predictor, demo_decision
from .errors import (
    Busy,
    InvalidInput,
    ModelInvalidOutput,
    ModelUnavailable,
    SessionRequired,
    TrackerError,
)
from .extraction import Extractor, extract_demo, prepare_input, run_extractor
from .feeds import FEEDS
from .timeline import Timeline

IDLE_SECONDS = 1800
MAX_SESSIONS = 64
HTTP_CODES: dict[int, ErrorCode] = {404: "not_found", 405: "method_not_allowed"}
logger = logging.getLogger(__name__)
EventId = Annotated[str, PathParam(pattern="^[a-f0-9]{20}$")]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


@dataclass
class _SessionState:
    tracker: Timeline
    touched: float = field(default_factory=monotonic)
    lock: Lock = field(default_factory=Lock)
    importing: bool = False
    closed: bool = False

    @contextmanager
    def use(self) -> Iterator[Timeline]:
        """Hold the session for one short read or update."""
        with self.lock:
            if self.closed:
                raise SessionRequired("Start a new session")
            yield self.tracker

    def expired(self) -> bool:
        """Report idleness. A session running an import is in use."""
        return not self.importing and monotonic() - self.touched >= IDLE_SECONDS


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
) -> FastAPI:
    """Build an isolated, single-process app with injectable model callables.

    At most max_extractions submitted notices are extracted at once, one per
    session. Further submissions receive a retryable error, which keeps worker
    threads available.
    Synthetic feeds always use the demo extractor.
    """
    sessions: dict[str, _SessionState] = {}
    guard = Lock()
    slots = BoundedSemaphore(max_extractions)

    def discard(token: str) -> None:
        # Callers hold guard. The flag stops requests that already found the state.
        state = sessions.pop(token, None)
        if state:
            state.closed = True

    def expire():
        with guard:
            for key, state in list(sessions.items()):
                if state.expired():
                    discard(key)

    @contextmanager
    def one_import(session: _SessionState) -> Iterator[None]:
        # Claim before preparing the notice. Otherwise a later revision can commit
        # first, or a client retry can take a second extraction slot.
        with guard:
            if session.importing:
                raise Busy("This session is importing a notice. Retry when it finishes.")
            session.importing = True
        try:
            yield
        finally:
            with guard:
                session.importing = False
                session.touched = monotonic()

    def run_limited(notice: Notice) -> Annotation:
        if not slots.acquire(blocking=False):
            raise Busy("The extractor is busy. Retry shortly.")
        try:
            return run_extractor(extract, notice)
        finally:
            slots.release()

    async def cleanup():
        while True:
            await asyncio.sleep(30)
            expire()

    @asynccontextmanager
    async def lifespan(app):
        worker = asyncio.create_task(cleanup())
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            sessions.clear()

    app = FastAPI(
        title="SmartNotice",
        version="1.0.0",
        lifespan=lifespan,
        description="Session-only academic tasks. Default predictions use demo rules.",
        responses={code: {"model": Error} for code in (401, 404, 409, 413, 422, 500, 502, 503)},
    )

    @app.middleware("http")
    async def private(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH"} and (
            not request.headers.get("content-length", "0").isdigit()
            or int(request.headers.get("content-length", "0")) > 750000
            or "transfer-encoding" in request.headers
        ):
            return _failure(413, "too_large", "Send a bounded request under 750 KB")
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error("internal: %s", _origin(exc))
            response = _failure(500, "internal", "Unexpected service error")
        response.headers["Cache-Control"] = "no-store"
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
        return state

    Current = Annotated[_SessionState, Depends(current)]

    @app.get("/health", tags=["service"])
    async def health() -> dict[str, str]:
        """Check service availability without touching a session."""
        return {"status": "ok"}

    @app.post("/v1/sessions", status_code=201, tags=["session"])
    def start(options: SessionRequest) -> Session:
        """Create an empty session or load the first synthetic snapshots."""
        expire()
        tracker = Timeline(predict)
        if options.demo:
            for source, feed in FEEDS.items():
                tracker.replay(feed[0])
                tracker.pending.append(source)
        token = secrets.token_urlsafe(32)
        with guard:
            if len(sessions) >= MAX_SESSIONS:
                raise Busy("Session capacity reached")
            sessions[token] = _SessionState(tracker)
        return Session(token=token, idle_seconds=IDLE_SECONDS)

    @app.delete("/v1/session", status_code=204, tags=["session"])
    def close(credentials: Credentials, session: Current) -> Response:
        """Drop the current bearer session and all of its in-memory state."""
        with guard:
            discard(credentials.credentials)
        return Response(status_code=204)

    @app.get("/v1/timeline", tags=["events"])
    def timeline(session: Current) -> Board:
        """List current tasks, change history and pending synthetic revisions."""
        with session.use() as tracker:
            return tracker.board()

    @app.get("/v1/changes", tags=["events"])
    def changes(session: Current, after: Annotated[int, Query(ge=0)] = 0) -> list[Change]:
        """Return session transitions with sequence strictly greater than after."""
        with session.use() as tracker:
            return tracker.changes[after:]

    @app.post("/v1/notices", tags=["ingestion"])
    def ingest(data: NoticeInput, session: Current) -> Board:
        """Process web text or a consent-referenced MIME snapshot idempotently."""
        with one_import(session):
            try:
                notice = prepare_input(data)
            except (ValueError, LookupError) as exc:
                raise InvalidInput from exc
            with session.use() as tracker:
                if not tracker.accepts(data.stream, notice):
                    return tracker.board()
            annotation = run_limited(notice)
            with session.use() as tracker:
                tracker.commit(data.stream, notice, annotation)
                return tracker.board()

    @app.post("/v1/watchers/{source}/poll", tags=["ingestion"])
    def poll(source: Source, session: Current) -> Board:
        """Replay the next synthetic snapshot, if available, for this feed."""
        with session.use() as tracker:
            tracker.poll(source)
            return tracker.board()

    @app.patch("/v1/events/{event_id}", tags=["events"])
    def edit(event_id: EventId, edit: Edit, session: Current) -> Board:
        """Change status or correct the displayed deadline at a known version."""
        with session.use() as tracker:
            tracker.edit(event_id, edit)
            return tracker.board()

    @app.put("/v1/profile", tags=["applicability"])
    def profile(profile: Student, session: Current) -> Board:
        """Replace the session profile and recompute applicability."""
        with session.use() as tracker:
            tracker.replace_profile(profile)
            return tracker.board()

    @app.post("/v1/events/{event_id}/answer", tags=["applicability"])
    def answer(event_id: EventId, answer: Answer, session: Current) -> Board:
        """Apply a pending follow-up answer and rescore the entire profile."""
        with session.use() as tracker:
            tracker.answer(event_id, answer)
            return tracker.board()

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    return app


app = create_app()
