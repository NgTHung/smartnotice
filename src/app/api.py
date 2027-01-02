"""Serve the same-origin tracker UI and its versioned OpenAPI contract."""

import asyncio
import logging
import sqlite3
from collections import deque
from collections.abc import Callable
from contextlib import ExitStack, asynccontextmanager, suppress
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from math import ceil
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from smartnotice.schemas import Annotation, Notice
from starlette.exceptions import HTTPException

from .account_routes import Credentials, account_router, address, login_checker
from .accounts import Accounts
from .agent_routes import agent_router
from .agents import Agents
from .bamibert import (
    SPACE_TEXT,
    check_worker_settings,
    extract_bamibert,
    extract_worker,
    space_configured,
    worker_configured,
)
from .checklist_writer import ChecklistWriter
from .clients import ClientLimit
from .contracts import (
    Ack,
    Answer,
    Board,
    CalendarLink,
    CalendarName,
    Change,
    ChecklistAnswers,
    Demo,
    DemoRequest,
    Edit,
    Error,
    ErrorCode,
    Merge,
    Option,
    ProfileField,
    SchoolNotice,
    SchoolSource,
    Seen,
    Snapshot,
    Source,
    Student,
    Submission,
    TaskDetail,
)
from .database import open_from_env
from .decisions import Predictor, demo_decision, predictor_from_env
from .errors import (
    Busy,
    Conflict,
    InvalidInput,
    ModelInvalidOutput,
    ModelUnavailable,
    NotFound,
    RateLimited,
    StorageUnavailable,
    TrackerError,
    UnknownEvent,
    WorkerUnavailable,
    origin,
)
from .extraction import Extractor, extract_demo, mail_stream, prepare_input, run_extractor
from .ical import calendar, has_dates, subscribed
from .model_processes import EXTRACTION_SECONDS, ModelProcesses
from .questions import PROFILE_OPTIONS
from .settings import flag_from_env, refuse_removed_login_setting, whole_number_from_env
from .spaces import DEMO_PREFIX, IDLE_SECONDS, Spaces, Workspace, log_storage_failure
from .store import Store
from .timeline import Timeline
from .vault import DecryptionError
from .web_feed import WebFeed
from .workspaces import AccountWorkspaces

REMOTE_IMPORTS_PER_HOUR = 12
REMOTE_DEMO_IMPORTS_PER_HOUR = 8
REMOTE_IMPORTS_PER_CLIENT = 4
MAX_ACCOUNTS = 1000
CLEANUP_SECONDS = 30
PRUNE_SECONDS = 24 * 3600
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
# Links of earlier versions have 32 characters, including uppercase letters.
FeedToken = Annotated[str, PathParam(pattern="^[A-Za-z0-9_-]{12,44}$")]
ICS = {200: {"description": "iCalendar text", "content": {"text/calendar": {}}}}


def _failure(status: int, code: ErrorCode, detail: str, headers=None) -> JSONResponse:
    return JSONResponse(Error(code=code, detail=detail).model_dump(), status, headers)


def create_app(
    *,
    extract: Extractor = extract_demo,
    models: ModelProcesses | None = None,
    predict: Predictor = demo_decision,
    max_extractions: int = 2,
    accounts: Accounts | None = None,
    workspaces: AccountWorkspaces | None = None,
    registration: bool = True,
    max_accounts: int = MAX_ACCOUNTS,
    store: Store | None = None,
    schools: WebFeed | None = None,
    clients: ClientLimit | None = None,
    checklists: ChecklistWriter | None = None,
    api_reference: bool = False,
) -> FastAPI:
    """Build an isolated, single-process app with injectable model callables.

    Local and BamiBERT imports each have max_extractions slots, one import per
    workspace, and at most one of them comes from a demo. Further submissions receive a
    retryable error, which keeps worker threads available. Synthetic feeds always use the
    demo extractor.

    models runs the extractor in separate processes instead of extract, and the app
    starts and stops them. Use it for a real model, because nothing can stop a call to
    extract that hangs. models start once, so the app then supports a single lifespan.

    accounts and workspaces belong together and use one database. With them, users
    register, log in and own one stored workspace each, which all their logins share.
    registration lets visitors create accounts until max_accounts exist. Without them,
    the service offers only demos, which live in memory. Calendar URLs need no login,
    because calendar apps cannot send one.

    store holds workspaces that earlier versions saved under a key. Their calendars stay
    readable, and a user can move one to an account.

    With schools, the app starts and stops the polling threads and lists the public
    notices. A feed starts once, so the app then supports a single lifespan. These
    notices reach neither the extractor nor a workspace unless a user submits the URL.

    clients bounds the demos of each network address, by default with ClientLimit().

    checklists sends the text of web notices to a language model, one task at a time and
    only when the client of a logged-in user asks. The app closes it.

    api_reference serves the Swagger and ReDoc pages. They run scripts from a CDN on
    the dashboard's origin, so keep them off in a public deployment. /openapi.json is
    always served.
    """
    if (accounts is None) != (workspaces is None):
        raise ValueError("Configure accounts and workspaces together")
    spaces = Spaces(predict, clients or ClientLimit(), workspaces)
    agents = Agents(workspaces.path, clock=workspaces.clock) if workspaces else None
    remote_slots = BoundedSemaphore(max_extractions)
    remote_demo = BoundedSemaphore(1)
    remote_calls: deque[tuple[float, str, bool]] = deque()
    guard = Lock()
    slots = BoundedSemaphore(max_extractions)
    demo_slot = BoundedSemaphore(1)  # Demos must leave a slot to signed-in users.
    if models:
        extract = models.extract
    logged_in = login_checker(accounts)

    def expire():
        spaces.expire()
        for storage in (store, accounts):
            try:
                if storage:
                    storage.purge()
            except (sqlite3.Error, OSError) as exc:
                # Expired rows are deleted on the next access; memory cleanup must continue.
                log_storage_failure(exc)

    def check_space_quota(now: float, client: str, demo: bool) -> None:
        while remote_calls and remote_calls[0][0] <= now - 3600:
            remote_calls.popleft()
        if len(remote_calls) >= REMOTE_IMPORTS_PER_HOUR:
            raise RateLimited(
                "BamiBERT hourly limit reached.",
                ceil(remote_calls[0][0] + 3600 - now),
            )
        if demo:
            demos = [at for at, _, from_demo in remote_calls if from_demo]
            if len(demos) >= REMOTE_DEMO_IMPORTS_PER_HOUR:
                raise RateLimited("BamiBERT demo limit reached.", ceil(demos[0] + 3600 - now))
        attempts = [at for at, owner, _ in remote_calls if owner == client]
        if len(attempts) >= REMOTE_IMPORTS_PER_CLIENT:
            raise RateLimited(
                "BamiBERT hourly limit for this client reached.",
                ceil(attempts[0] + 3600 - now),
            )

    def run_limited(
        space: Workspace,
        notice: Notice,
        client: str | None,
        recheck: Callable[[], None] | None = None,
        *,
        worker_only: bool = False,
    ) -> Annotation:
        pool, demo_pool = (remote_slots, remote_demo) if client is not None else (slots, demo_slot)
        with ExitStack() as held:
            for slot in (pool,) if space.account else (demo_pool, pool):
                if not slot.acquire(blocking=False):
                    raise Busy("The extractor is busy. Retry shortly.")
                held.callback(slot.release)
            if client is None:
                with spaces.one_extraction(space):
                    return run_extractor(extract, notice)

            use_worker = worker_configured()
            if use_worker:
                held.enter_context(spaces.one_extraction(space))
                try:
                    extractor = (
                        extract_worker
                        if recheck is None
                        else partial(extract_worker, authorize=recheck)
                    )
                    return run_extractor(extractor, notice)
                except WorkerUnavailable:
                    if worker_only or not space_configured() or len(notice.text) > SPACE_TEXT:
                        raise
            else:
                if worker_only:
                    raise ModelUnavailable("The BamiBERT worker is not configured on this server.")
                if not space_configured():
                    raise ModelUnavailable("BamiBERT is not configured on this server.")
                if len(notice.text) > SPACE_TEXT:
                    raise InvalidInput(f"Expected text up to {SPACE_TEXT} characters")

            demo = not space.account
            if recheck is not None:
                # An upload whose pairing ended must not use up the shared quota.
                recheck()
            with guard:
                now = monotonic()
                check_space_quota(now, client, demo)
                if not use_worker:
                    held.enter_context(spaces.one_extraction(space))
                remote_calls.append((now, client, demo))
            extractor = (
                extract_bamibert
                if recheck is None
                else partial(extract_bamibert, authorize=recheck)
            )
            return run_extractor(extractor, notice)

    def import_notice(
        space: Workspace,
        stream: str,
        notice: Notice,
        *,
        current: bool = False,
        remote_client: str | None = None,
        worker_only: bool = False,
        preserve_extractor: bool = False,
        recheck: Callable[[], None] | None = None,
        agent_id: str | None = None,
        page_url: str | None = None,
    ) -> Board:
        """Extract and commit a prepared notice. Callers hold the import claim.

        Run recheck with the workspace locked just before committing extracted tasks.
        page_url is the address that the server read the notice from. A replay still
        links it to tasks that an older version saved without one.
        """
        with space.use() as tracker:
            if not tracker.accepts(
                stream,
                notice,
                current=current,
                remote=remote_client is not None,
                preserve_extractor=preserve_extractor,
            ):
                changed = []
                if current or notice.source_type == "email":
                    changed = tracker.refresh_title(stream, notice)
                if page_url:
                    linked = tracker.link_page(stream, page_url)
                    changed.extend(event_id for event_id in linked if event_id not in changed)
                if changed:
                    return spaces.publish(space, changed, agent_id=agent_id)
                return space.view()
        annotation = run_limited(space, notice, remote_client, recheck, worker_only=worker_only)
        with space.use() as tracker:
            if recheck is not None:
                recheck()
            changed = tracker.commit(
                stream, notice, annotation, remote=remote_client is not None, current=current
            )
            if page_url:
                tracker.link_page(stream, page_url)
            return spaces.publish(space, changed, agent_id=agent_id)

    def import_mail(
        space: Workspace,
        notice: Notice,
        stream: str,
        client: str,
        agent_id: str,
        recheck: Callable[[], None],
    ) -> int:
        with space.use() as tracker:
            recheck()
            target, linked = tracker.mail_stream(stream, notice)
            if target is None:
                if linked:
                    spaces.publish(space, agent_id=agent_id)
                return 0
        board = import_notice(
            space, target, notice, remote_client=client, recheck=recheck, agent_id=agent_id
        )
        return len(board.changed)

    def described(space: Workspace, tracker: Timeline, event_id: str) -> TaskDetail:
        """Return a task detail that tells whether a checklist can be requested."""
        offered = checklists is not None and space.account is not None
        available = offered and tracker.wants_checklist(event_id)
        detail = tracker.detail(event_id, schools.listed_page if schools else None)
        return detail.model_copy(update={"checklist_available": available})

    async def cleanup():
        pruned = None
        while True:
            await asyncio.sleep(CLEANUP_SECONDS)
            try:
                await asyncio.to_thread(expire)
                if pruned is None or monotonic() - pruned >= PRUNE_SECONDS:
                    await asyncio.to_thread(spaces.prune, datetime.now(UTC).date())
                    pruned = monotonic()
            except Exception as exc:  # The next cycle tries again.
                logger.error("cleanup: %s", origin(exc))

    @asynccontextmanager
    async def lifespan(app):
        worker = asyncio.create_task(cleanup())
        if models:
            models.start()
        if schools:
            schools.start()
        try:
            yield
        finally:
            if models:
                await asyncio.to_thread(models.stop)
            if schools:
                await asyncio.to_thread(schools.stop)
            if checklists:
                checklists.close()
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            spaces.clear()

    app = FastAPI(
        title="SmartNotice",
        version="2.2.0",
        lifespan=lifespan,
        docs_url="/docs" if api_reference else None,
        redoc_url="/redoc" if api_reference else None,
        description="Academic task timeline. Default predictions use demo rules.",
        responses={
            code: {"model": Error}
            for code in (401, 403, 404, 409, 410, 413, 422, 429, 500, 502, 503)
        },
    )

    @app.middleware("http")
    async def private(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and (
            not request.headers.get("content-length", "0").isdigit()
            or int(request.headers.get("content-length", "0")) > 750000
            or "transfer-encoding" in request.headers
        ):
            response = _failure(413, "too_large", "Send a bounded request under 750 KB")
        else:
            try:
                response = await call_next(request)
            except Exception as exc:
                logger.error("internal: %s", origin(exc))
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
            logger.warning("%s: %s", exc.code, exc.location or origin(exc.__cause__ or exc))
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return _failure(exc.status, exc.code, str(exc), headers)

    @app.exception_handler(sqlite3.Error)
    async def unsaved(request, exc):
        log_storage_failure(exc)
        return await rejected(request, StorageUnavailable("Storage failed. Retry later."))

    @app.exception_handler(DecryptionError)
    async def unreadable(request, exc):
        log_storage_failure(exc)
        return await rejected(request, StorageUnavailable("The stored data cannot be read."))

    @app.exception_handler(HTTPException)
    async def refused(request, exc):
        if exc.status_code == 400:  # FastAPI could not decode the JSON body.
            return await rejected(request, InvalidInput())
        code = HTTP_CODES.get(exc.status_code, "invalid_input")
        return _failure(exc.status_code, code, exc.detail, exc.headers)

    def current(credentials: Credentials) -> Workspace:
        # Return without the workspace lock. A dependency holding it across requests
        # lets waiting requests occupy every worker thread its owner needs.
        if credentials and credentials.credentials.startswith(DEMO_PREFIX):
            return spaces.demo(credentials.credentials)
        return spaces.owned(logged_in(credentials)[1])

    Current = Annotated[Workspace, Depends(current)]

    app.include_router(
        account_router(
            accounts,
            spaces,
            store,
            logged_in,
            registration=registration,
            max_accounts=max_accounts,
            checklists=checklists is not None,
        )
    )

    app.include_router(agent_router(agents, spaces, logged_in, import_mail))

    @app.get("/health", tags=["service"])
    async def health() -> dict[str, str]:
        """Check service availability without touching a workspace."""
        return {"status": "ok"}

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

    @app.post("/v1/demo", status_code=201, tags=["demo"])
    def start(options: DemoRequest, request: Request) -> Demo:
        """Open a temporary workspace that needs no account and stores nothing.

        `replaces` names a demo to close once the new one is open. A failed start keeps
        it.
        """
        expire()
        token = spaces.open_demo(address(request), empty=options.empty, replaces=options.replaces)
        return Demo(token=token, idle_seconds=IDLE_SECONDS)

    @app.delete("/v1/demo", status_code=204, tags=["demo"])
    def close(credentials: Credentials) -> Response:
        """Discard the demo sent as the bearer token."""
        spaces.close_demo(credentials.credentials if credentials else "")
        return Response(status_code=204)

    @app.get("/v1/timeline", tags=["events"])
    def timeline(space: Current) -> Board:
        """List current tasks and pending synthetic revisions."""
        with space.use():
            return space.view()

    @app.get("/v1/changes", tags=["events"])
    def changes(space: Current, after: Annotated[int, Query(ge=0)] = 0) -> list[Change]:
        """Return workspace transitions with sequence strictly greater than after.

        Start from `last_change` of the timeline. When a later transition was removed,
        the answer is 410 `history_removed`, and the client loads the timeline again.
        """
        with space.use() as tracker:
            return tracker.changes_after(after)

    @app.post("/v1/notices", tags=["ingestion"])
    def ingest(data: Submission, space: Current, request: Request) -> Board:
        """Process web text, a school page or a consent-referenced MIME snapshot idempotently."""
        with spaces.one_submission(space):
            if data.kind == "url":
                if schools is None:
                    raise InvalidInput("This server follows no school site")
                with spaces.one_page(space):
                    page = schools.read_page(data.url, address(request))
                    with spaces.one_import(space):
                        return import_notice(
                            space,
                            page.stream,
                            page.notice,
                            page_url=page.url,
                            current=True,
                            remote_client=address(request) if data.use_bamibert else None,
                            worker_only=data.worker_only,
                        )
            with spaces.one_import(space):
                try:
                    notice = prepare_input(data)
                except (ValueError, LookupError) as exc:
                    raise InvalidInput from exc
                return import_notice(
                    space,
                    data.stream or mail_stream(notice.raw_sha256),
                    notice,
                    preserve_extractor=data.kind == "web" and data.preserve_extractor,
                    remote_client=address(request) if data.use_bamibert else None,
                )

    @app.post("/v1/watchers/{source}/poll", tags=["ingestion"])
    def poll(source: Source, space: Current) -> Board:
        """Replay the next synthetic snapshot, if available, for this feed."""
        with space.use() as tracker:
            return spaces.publish(space, tracker.poll(source))

    @app.get("/v1/events/{event_id}", tags=["events"])
    def detail(event_id: EventId, space: Current) -> TaskDetail:
        """Return one task with its evidence, question and history."""
        with space.use() as tracker:
            return described(space, tracker, event_id)

    @app.delete("/v1/events", tags=["events"])
    def clear(space: Current) -> Board:
        """Delete all tasks with their evidence, history and known notices.

        The profile, calendar link and paired computers stay, and the same notices can add
        their tasks again. The answer is 503 `busy` while the workspace reads a notice,
        because its tasks would appear after the deletion.
        """
        with spaces.one_page(space), spaces.one_import(space), space.use() as tracker:
            tracker.clear()
            return spaces.publish(space)

    @app.delete("/v1/events/{event_id}", tags=["events"])
    def remove(event_id: EventId, version: Annotated[int, Query(ge=1)], space: Current) -> Board:
        """Delete the displayed version of a task with its evidence and history.

        The same notice does not add the task again, but a changed one does.
        """
        with space.use() as tracker:
            tracker.remove(event_id, version)
            return spaces.publish(space)

    @app.patch("/v1/events/{event_id}", tags=["events"])
    def edit(event_id: EventId, edit: Edit, space: Current) -> Board:
        """Change status or correct displayed dates at a known version."""
        with space.use() as tracker:
            tracker.edit(event_id, edit)
            return spaces.publish(space)

    @app.post("/v1/events/{event_id}/seen", tags=["events"])
    def seen(event_id: EventId, ack: Seen, space: Current) -> Board:
        """Clear the change alerts the user has seen on the displayed version."""
        with space.use() as tracker:
            tracker.acknowledge(event_id, ack)
            return spaces.publish(space)

    @app.post("/v1/events/{event_id}/merge", tags=["events"])
    def merge(event_id: EventId, merge: Merge, space: Current) -> Board:
        """Fold the displayed event into the event it updates."""
        with space.use() as tracker:
            tracker.merge(event_id, merge)
            return spaces.publish(space)

    @app.post("/v1/events/{event_id}/separate", tags=["events"])
    def separate(event_id: EventId, ack: Ack, space: Current) -> Board:
        """Dismiss a merge suggestion and keep both events."""
        with space.use() as tracker:
            tracker.separate(event_id, ack)
            return spaces.publish(space)

    @app.get("/v1/events/{event_id}/calendar", tags=["calendar"], responses=ICS)
    def event_calendar(event_id: EventId, space: Current) -> Response:
        """Download one task's dates as an iCalendar file."""
        with space.use() as tracker:
            task = tracker.events.get(event_id)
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
    def profile(profile: Student, space: Current) -> Board:
        """Replace the workspace profile and recompute applicability."""
        with space.use() as tracker:
            tracker.replace_profile(profile)
            return spaces.publish(space)

    @app.post("/v1/events/{event_id}/answer", tags=["applicability"])
    def answer(event_id: EventId, answer: Answer, space: Current) -> Board:
        """Store a profile value and rescore every task, or decide this task only.

        `applies` takes yes, no or unsure for an unclear or already answered task, and for
        mail that applies because it reached the student.
        Other fields must match the pending question.
        """
        with space.use() as tracker:
            tracker.answer(event_id, answer)
            return spaces.publish(space)

    @app.post("/v1/events/{event_id}/checklist", tags=["applicability"])
    def request_checklist(event_id: EventId, ack: Ack, space: Current) -> TaskDetail:
        """Turn the requirements of a web notice into questions for the student.

        The service sends the text of the notice to a language model, but never the
        profile, an answer or mail. A task that already has a current checklist keeps it.
        The answer is 409 for a demo, for a service without a model, for a task that needs
        no checklist, and when the task changed while the model was writing.
        """
        if checklists is None or space.account is None:
            raise Conflict("No checklist is available here")
        with spaces.one_checklist(space):
            with space.use() as tracker:
                wanted = tracker.checklist_request(event_id, ack.version)
                if wanted is None:
                    return described(space, tracker, event_id)
            draft = checklists.write(space.account, wanted)
            with space.use() as tracker:
                tracker.store_checklist(event_id, ack.version, wanted, draft, checklists.model)
                spaces.publish(space)
                return described(space, tracker, event_id)

    @app.put("/v1/events/{event_id}/checklist", tags=["applicability"])
    def submit_checklist(event_id: EventId, answers: ChecklistAnswers, space: Current) -> Board:
        """Decide the task from the student's answers to its current checklist."""
        with space.use() as tracker:
            tracker.submit_checklist(event_id, answers)
            return spaces.publish(space)

    @app.post("/v1/calendar", status_code=201, tags=["calendar"])
    def create_calendar(space: Current) -> CalendarLink:
        """Create the calendar link of an account; a demo has none."""
        return CalendarLink(path=spaces.set_calendar(space, replace=False))

    @app.post("/v1/calendar/rotate", tags=["calendar"])
    def rotate_calendar(space: Current) -> CalendarLink:
        """Replace the calendar path; the previous subscription URL stops working."""
        return CalendarLink(path=spaces.set_calendar(space, replace=True))

    @app.put("/v1/calendar", tags=["calendar"])
    def name_calendar(data: CalendarName, space: Current) -> CalendarLink:
        """Create or rename the calendar link; the previous subscription URL stops working.

        Repeating the current name returns the current link unchanged.
        """
        return CalendarLink(path=spaces.name_calendar(space, data.name))

    @app.delete("/v1/calendar", status_code=204, tags=["calendar"])
    def delete_calendar(space: Current) -> Response:
        """Disable the calendar link; the stored timeline stays."""
        spaces.remove_calendar(space)
        return Response(status_code=204)

    @app.get("/calendar/{feed}.ics", tags=["calendar"], responses=ICS)
    def feed(feed: FeedToken) -> Response:
        """Serve the applicable dated tasks of a stored workspace to calendar apps.

        The path is a read-only secret, so the request needs no bearer token.
        """
        state = workspaces.by_calendar(feed) if workspaces else None
        if state is None and store:
            state = store.by_feed(feed)
        if state is None:
            raise NotFound("Unknown calendar")
        saved = Timeline.restore(Snapshot.model_validate_json(state), predict)
        tasks = subscribed(saved.events.values())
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
    refuse_removed_login_setting()
    check_worker_settings()
    registration = flag_from_env("SMARTNOTICE_REGISTRATION", default=True)
    max_accounts = whole_number_from_env("SMARTNOTICE_MAX_ACCOUNTS", MAX_ACCOUNTS, 100000)
    timeout = whole_number_from_env("SMARTNOTICE_EXTRACTION_TIMEOUT", EXTRACTION_SECONDS, 600)
    opened = open_from_env()
    globals()["app"] = service = create_app(
        models=ModelProcesses(timeout=timeout),
        predict=predictor_from_env(),
        accounts=Accounts(opened[0]) if opened else None,
        workspaces=AccountWorkspaces(*opened) if opened else None,
        registration=registration,
        max_accounts=max_accounts,
        store=Store.from_env(),
        schools=WebFeed.from_env(),
        clients=ClientLimit.from_env(),
        checklists=ChecklistWriter.from_env(),
        api_reference=flag_from_env("SMARTNOTICE_API_REFERENCE"),
    )
    return service
