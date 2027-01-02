"""Classify tracker failures into stable codes that never echo submitted content."""

from collections.abc import Iterator
from contextlib import contextmanager

from .contracts import ErrorCode


def origin(exc: BaseException) -> str:
    """Name the type and location of an error, whose message can quote private text."""
    frame = exc.__traceback__
    while frame.tb_next:
        frame = frame.tb_next
    return f"{type(exc).__name__} at {frame.tb_frame.f_code.co_filename}:{frame.tb_lineno}"


class TrackerError(Exception):
    """Carry a client-safe message with its HTTP status and stable code.

    `location` names where a model process failed, because its traceback stays there.
    """

    status = 500
    code: ErrorCode = "internal"
    retry_after: int | None = None
    location: str | None = None


class SessionRequired(TrackerError):
    """Reject a closed or expired demo."""

    status, code = 401, "session_required"


class LoginRequired(TrackerError):
    """Reject a missing, expired or revoked login."""

    status, code = 401, "login_required"


class RegistrationClosed(TrackerError):
    """Refuse a new account where only the operator creates them."""

    status, code = 403, "registration_closed"


class InvalidCredentials(TrackerError):
    """Reject a login or confirmation without saying which part of it was wrong."""

    status, code = 401, "invalid_credentials"


class AgentRevoked(TrackerError):
    """Reject a missing or revoked agent token."""

    status, code = 401, "agent_revoked"


class TooManyAttempts(TrackerError):
    """Pause login, registration, confirmation or pairing attempts."""

    status, code = 429, "too_many_attempts"

    def __init__(self, retry_after: int):
        super().__init__("Too many attempts. Retry later.")
        self.retry_after = retry_after


class NotFound(TrackerError):
    """Reject an unknown or expired workspace key or calendar path."""

    status, code = 404, "not_found"


class UnknownEvent(NotFound):
    """Identify an event absent from the current workspace."""


class Conflict(TrackerError):
    """Reject stale edits, unsupported questions and ambiguous task keys."""

    status, code = 409, "conflict"


class AgentOutdated(Conflict):
    """Require an agent with current mail filtering rules."""

    code = "agent_outdated"


class TermsOutdated(Conflict):
    """Require acceptance of the current storage notice."""

    code = "terms_outdated"


class WorkspaceRequired(Conflict):
    """Report an account without a stored workspace."""

    code = "workspace_required"

    def __init__(self) -> None:
        super().__init__("Accept the storage notice first")


class SessionFull(Conflict):
    """Reject a notice that would exceed a workspace limit."""

    code = "session_full"

    def __init__(self) -> None:
        super().__init__("This timeline is full. Remove tasks you no longer need.")


class HistoryRemoved(TrackerError):
    """Tell a client that changes after its last sequence are missing."""

    status, code = 410, "history_removed"

    def __init__(self) -> None:
        super().__init__("Earlier changes were removed. Load the timeline again.")


class InvalidInput(TrackerError):
    """Reject input that cannot be prepared or read by the selected extractor."""

    status, code = 422, "invalid_input"

    def __init__(self, detail: str = "Invalid input or unsupported notice format"):
        super().__init__(detail)


class PageRejected(TrackerError):
    """Refuse a submitted page that cannot serve as a notice."""

    status, code = 422, "page_rejected"


class PageUnavailable(TrackerError):
    """Report a school site that did not deliver the submitted page."""

    status, code = 502, "page_unavailable"

    def __init__(self, retry_after: int | None = None):
        super().__init__("The school site did not deliver this page. Retry later.")
        self.retry_after = retry_after


class NoEvents(TrackerError):
    """Report a readable notice in which the extractor found no task."""

    status, code = 422, "no_events"


class ModelInvalidOutput(TrackerError):
    """Report model output that violates the evidence or probability contract."""

    status, code = 502, "model_invalid_output"

    def __init__(self, detail: str, retry_after: int | None = None):
        super().__init__(detail)
        self.retry_after = retry_after


class ModelUnavailable(TrackerError):
    """Report a model that failed to answer."""

    status, code = 503, "model_unavailable"

    def __init__(self, detail: str, retry_after: int | None = None):
        super().__init__(detail)
        self.retry_after = retry_after


class WorkerUnavailable(ModelUnavailable):
    """Report a worker failure that permits a Space fallback."""


class ExtractionTimeout(TrackerError):
    """Report a notice whose extraction was stopped at the time limit."""

    status, code = 503, "extraction_timeout"

    def __init__(self) -> None:
        super().__init__("Reading this notice took too long. Submit it again.")


class Busy(TrackerError):
    """Ask the client to retry after a bounded resource is released."""

    status, code = 503, "busy"
    retry_after = 5


class RateLimited(TrackerError):
    """Refuse work above an hourly or per-client limit."""

    status, code = 429, "rate_limited"

    def __init__(self, detail: str, retry_after: int):
        super().__init__(detail)
        self.retry_after = retry_after


class StorageUnavailable(TrackerError):
    """Report that accounts are disabled, full or failing to load or save."""

    status, code = 503, "storage_unavailable"


@contextmanager
def model_errors() -> Iterator[None]:
    """Translate failures of an injected model callable into tracker errors.

    Tracker errors pass through, so a model can reject unsupported input itself.
    ValueError, LookupError and TypeError mean unusable output. Any other
    exception means that the model is unavailable.
    """
    try:
        yield
    except TrackerError:
        raise
    except (ValueError, LookupError, TypeError) as exc:
        raise ModelInvalidOutput("The model returned an invalid result") from exc
    except Exception as exc:
        raise ModelUnavailable("The model is unavailable. Retry later.") from exc
