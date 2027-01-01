"""Serve pairing codes and account-owned computer management."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from .account_routes import ADDRESS_ATTEMPTS, address
from .accounts import LoginThrottle
from .agents import CODE_SECONDS, Agents, AgentsFull
from .contracts import AgentToken, PairedComputer, PairingCode, PairRequest
from .errors import (
    Conflict,
    InvalidCredentials,
    NotFound,
    StorageUnavailable,
    TermsOutdated,
    TooManyAttempts,
    WorkspaceRequired,
)
from .spaces import Spaces
from .workspaces import TERMS_VERSION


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
    agents: Agents | None, spaces: Spaces, logged_in: Callable[..., tuple[str, str]]
) -> APIRouter:
    """Build the pairing, listing and revocation routes under /v1/agents."""
    router = APIRouter(prefix="/v1", tags=["agents"])
    addresses = LoginThrottle(attempts=ADDRESS_ATTEMPTS)
    Owner = Annotated[tuple[str, str], Depends(logged_in)]

    def available() -> Agents:
        if agents is None:
            raise StorageUnavailable("Accounts are disabled")
        return agents

    Storage = Annotated[Agents, Depends(available)]

    @router.post("/agents/pairing-codes", status_code=201)
    def issue_code(owner: Owner, storage: Storage) -> PairingCode:
        """Replace the account's pending code and return its lifetime in seconds."""
        account = owner[1]
        check_terms(spaces, account)
        try:
            code = storage.new_code(account)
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
        if not storage.revoke(owner[1], id):
            raise NotFound("Paired computer not found")
        return Response(status_code=204)

    return router
