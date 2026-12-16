"""Serve the same-origin tracker UI and its versioned OpenAPI contract."""

import asyncio
import secrets
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from .bamibert import SpaceError
from .contracts import (
    Answer,
    Board,
    Change,
    Edit,
    Error,
    NoticeInput,
    Session,
    SessionRequest,
    Source,
    Student,
)
from .decisions import Predictor, demo_decision
from .extraction import Extractor, extract_demo
from .feeds import FEEDS
from .timeline import Conflict, Timeline, UnknownEvent

IDLE_SECONDS = 1800
EventId = Annotated[str, PathParam(pattern="^[a-f0-9]{20}$")]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


@dataclass
class _SessionState:
    tracker: Timeline
    touched: float = field(default_factory=monotonic)
    lock: Lock = field(default_factory=Lock)


def create_app(*, extract: Extractor = extract_demo, predict: Predictor = demo_decision) -> FastAPI:
    """Build an isolated, single-process app with injectable model callables."""
    sessions: dict[str, _SessionState] = {}
    guard = Lock()

    def expire():
        cutoff = monotonic() - IDLE_SECONDS
        with guard:
            for key, state in list(sessions.items()):
                if state.touched <= cutoff:
                    del sessions[key]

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
        responses={code: {"model": Error} for code in (401, 404, 409, 413, 422, 503)},
    )

    @app.middleware("http")
    async def private(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH"} and (
            not request.headers.get("content-length", "0").isdigit()
            or int(request.headers.get("content-length", "0")) > 750000
            or "transfer-encoding" in request.headers
        ):
            return JSONResponse({"detail": "Send a bounded request under 750 KB"}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        if isinstance(exc, Conflict):
            return JSONResponse({"detail": str(exc)}, 409)
        return JSONResponse({"detail": "Invalid input or unsupported notice format"}, 422)

    @app.exception_handler(SpaceError)
    async def space_unavailable(request, exc):
        return JSONResponse(
            {"detail": "BamiBERT unavailable. Check server configuration or retry."}, 503
        )

    @app.exception_handler(UnknownEvent)
    async def missing(request, exc):
        return JSONResponse({"detail": "Unknown event"}, 404)

    def current(credentials: Credentials):
        token = credentials.credentials if credentials else ""
        with guard:
            state = sessions.get(token)
            if state is None or monotonic() - state.touched >= IDLE_SECONDS:
                sessions.pop(token, None)
                raise HTTPException(401, "Start a new session")
            state.touched = monotonic()
        with state.lock:
            yield state.tracker

    Tracker = Annotated[Timeline, Depends(current)]

    @app.get("/health", tags=["service"])
    def health() -> dict[str, str]:
        """Check service availability without touching a session."""
        return {"status": "ok"}

    @app.post("/v1/sessions", status_code=201, tags=["session"])
    def start(options: SessionRequest) -> Session:
        """Create an empty session or load the first synthetic snapshots."""
        expire()
        tracker = Timeline(extract, predict)
        if options.demo:
            for source, feed in FEEDS.items():
                tracker.ingest(feed[0], synthetic=True)
                tracker.pending.append(source)
        token = secrets.token_urlsafe(32)
        with guard:
            if len(sessions) >= 64:
                raise HTTPException(503, "Session capacity reached")
            sessions[token] = _SessionState(tracker)
        return Session(token=token, idle_seconds=IDLE_SECONDS)

    @app.delete("/v1/session", status_code=204, tags=["session"])
    def close(credentials: Credentials, tracker: Tracker) -> Response:
        """Drop the current bearer session and all of its in-memory state."""
        with guard:
            sessions.pop(credentials.credentials, None)
        return Response(status_code=204)

    @app.get("/v1/timeline", tags=["events"])
    def timeline(tracker: Tracker) -> Board:
        """List current tasks, change history and pending synthetic revisions."""
        return tracker.board()

    @app.get("/v1/changes", tags=["events"])
    def changes(tracker: Tracker, after: Annotated[int, Query(ge=0)] = 0) -> list[Change]:
        """Return session transitions with sequence strictly greater than after."""
        return tracker.changes[after:]

    @app.post("/v1/notices", tags=["ingestion"])
    def ingest(data: NoticeInput, tracker: Tracker) -> Board:
        """Process web text or a consent-referenced MIME snapshot idempotently."""
        tracker.ingest(data)
        return tracker.board()

    @app.post("/v1/watchers/{source}/poll", tags=["ingestion"])
    def poll(source: Source, tracker: Tracker) -> Board:
        """Replay the next synthetic snapshot, if available, for this feed."""
        tracker.poll(source)
        return tracker.board()

    @app.patch("/v1/events/{event_id}", tags=["events"])
    def edit(event_id: EventId, edit: Edit, tracker: Tracker) -> Board:
        """Change status or correct the displayed deadline at a known version."""
        tracker.edit(event_id, edit)
        return tracker.board()

    @app.put("/v1/profile", tags=["applicability"])
    def profile(profile: Student, tracker: Tracker) -> Board:
        """Replace the session profile and recompute applicability."""
        tracker.replace_profile(profile)
        return tracker.board()

    @app.post("/v1/events/{event_id}/answer", tags=["applicability"])
    def answer(event_id: EventId, answer: Answer, tracker: Tracker) -> Board:
        """Apply a pending follow-up answer and rescore the entire profile."""
        tracker.answer(event_id, answer)
        return tracker.board()

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    return app


app = create_app()
