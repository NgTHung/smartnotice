"""Serve pairing, computer management and redacted mail uploads."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from smartnotice.schemas import Notice

from .account_routes import ADDRESS_ATTEMPTS, Credentials, address
from .accounts import LoginThrottle
from .agents import CODE_SECONDS, Agent, Agents, AgentsFull
from .contracts import (
    AgentStatus,
    AgentToken,
    MailReceipt,
    MailUpload,
    PairedComputer,
    PairingCode,
    PairRequest,
)
from .errors import (
    AgentOutdated,
    AgentRevoked,
    Conflict,
    InvalidCredentials,
    NotFound,
    StorageUnavailable,
    TermsOutdated,
    TooManyAttempts,
    WorkspaceRequired,
)
from .extraction import prepare_mail
from .spaces import Spaces, Workspace
from .workspaces import TERMS_VERSION

MIN_FILTER_VERSION = 3


def check_terms(spaces: Spaces, account: str) -> None:
    """Require a stored workspace with the current storage notice accepted."""
    if spaces.storage is None:
        raise StorageUnavailable("Accounts are disabled")
    version = spaces.storage.terms(account)
    if version is None:
        raise WorkspaceRequired()
    if version < TERMS_VERSION:
        raise TermsOutdated("Accept the current storage notice in the dashboard first")


def agent_router(
    agents: Agents | None,
    spaces: Spaces,
    logged_in: Callable[..., tuple[str, str]],
    import_mail: Callable[[Workspace, Notice, str, str, str, Callable[[], None]], int],
) -> APIRouter:
    """Build the computer management and agent upload and status routes."""
    router = APIRouter(prefix="/v1", tags=["agents"])
    addresses = LoginThrottle(attempts=ADDRESS_ATTEMPTS)
    Owner = Annotated[tuple[str, str], Depends(logged_in)]

    def available() -> Agents:
        if agents is None:
            raise StorageUnavailable("Accounts are disabled")
        return agents

    Storage = Annotated[Agents, Depends(available)]

    def paired(credentials: Credentials) -> Agent:
        if credentials is not None and agents is not None:
            if computer := agents.owner(credentials.credentials):
                return computer
        raise AgentRevoked("Pair this computer again")

    Computer = Annotated[Agent, Depends(paired)]

    @router.post("/agents/pairing-codes", status_code=201)
    def issue_code(owner: Owner, storage: Storage) -> PairingCode:
        """Replace the account's pending code and return its lifetime in seconds."""
        login, account = owner
        check_terms(spaces, account)
        try:
            code = storage.new_code(account, login)
        except AgentsFull:
            raise Conflict("This workspace already has five paired computers") from None
        except ValueError:
            raise WorkspaceRequired() from None
        return PairingCode(code=code, expires_in=CODE_SECONDS)

    @router.post("/agents", status_code=201)
    def pair(data: PairRequest, request: Request, storage: Storage) -> AgentToken:
        """Exchange a one-time code for the new computer's token."""
        if seconds := addresses.wait(address(request)):
            raise TooManyAttempts(seconds)
        token = storage.pair(data.code, data.name)
        if token is None:
            raise InvalidCredentials("Invalid or expired pairing code")
        return AgentToken(token=token)

    @router.get("/agents")
    def list_computers(owner: Owner, storage: Storage) -> list[PairedComputer]:
        """List the account's paired computers with UTC timestamps."""
        computers = []
        for row in storage.list(owner[1]):
            last_upload = row["last_upload"]
            computers.append(
                PairedComputer(
                    id=row["id"],
                    name=row["name"],
                    paired=datetime.fromtimestamp(row["paired"], UTC),
                    last_upload=datetime.fromtimestamp(last_upload, UTC)
                    if last_upload is not None
                    else None,
                )
            )
        return computers

    @router.delete("/agents/{id}", status_code=204)
    def revoke(id: str, owner: Owner, storage: Storage) -> Response:
        """Revoke a computer paired to this account, or return 404."""
        account = owner[1]
        try:
            with spaces.owned(account).use():
                if storage.revoke(account, id):
                    return Response(status_code=204)
        except WorkspaceRequired:
            pass
        raise NotFound("Paired computer not found")

    @router.get("/agent/status")
    def status(computer: Computer) -> AgentStatus:
        """Return the computer name and the UTC expiry date if it is within 30 days."""
        storage = spaces.storage
        ends = storage.ends(computer.account) if storage is not None else None
        if ends is None:
            raise AgentRevoked("Pair this computer again")
        deletes_on = (
            datetime.fromtimestamp(ends, UTC).date()
            if ends - storage.clock() <= 30 * 86400
            else None
        )
        return AgentStatus(name=computer.name, deletes_on=deletes_on)

    @router.post("/agent/notices")
    def upload(
        data: MailUpload,
        request: Request,
        computer: Computer,
        credentials: Credentials,
        storage: Storage,
    ) -> MailReceipt:
        """Prepare and import redacted mail, returning the number of tasks changed."""

        def recheck() -> None:
            paired(credentials)

        try:
            check_terms(spaces, computer.account)
            if data.filter_version < MIN_FILTER_VERSION:
                raise AgentOutdated("Update the agent before uploading mail")
            spaces.admit_mail(computer.account)
            space = spaces.owned(computer.account)
            with spaces.one_import(space):
                storage.uploaded(computer.id)
                changed = import_mail(
                    space, prepare_mail(data), data.stream, address(request), computer.id, recheck
                )
        except WorkspaceRequired:
            recheck()
            raise
        return MailReceipt(changed=changed)

    return router
