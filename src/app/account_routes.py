"""Serve registration, login and the management of an account and its stored data."""

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .accounts import (
    LOGIN_SECONDS,
    AccountExists,
    Accounts,
    AccountsFull,
    LoginThrottle,
    check_new_account,
    normalize_username,
    token_hash,
)
from .clients import client_key
from .contracts import (
    AccountInfo,
    AuthOptions,
    Board,
    Error,
    Login,
    LoginRequest,
    PasswordConfirmation,
    StorageConsent,
    WorkspaceKey,
)
from .errors import (
    Busy,
    Conflict,
    InvalidCredentials,
    InvalidInput,
    LoginRequired,
    NotFound,
    RegistrationClosed,
    StorageUnavailable,
    TooManyAttempts,
    WorkspaceRequired,
)
from .spaces import Spaces, log_storage_failure
from .store import Store
from .workspaces import TERMS_VERSION

MAX_PASSWORD_CHECKS = 4  # Each check holds 16 MiB and a worker thread.
LOGIN_WAIT_SECONDS = 3
ADDRESS_ATTEMPTS = 100  # Per 15 minutes. A class can share one address.
ADDRESS_REGISTRATIONS = 40  # Per hour. A class can register behind one address.
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]
LIMITED = {429: {"model": Error}}


def address(request: Request) -> str:
    """Return the limit key of the client that sent the request."""
    return client_key(request.client.host if request.client else None)


def login_checker(accounts: Accounts | None) -> Callable[[Credentials], tuple[str, str]]:
    """Return a dependency that yields the login token hash and the account ID.

    The CLI can end a login from another process, so every request reads the database.
    """

    def logged_in(credentials: Credentials) -> tuple[str, str]:
        login = token_hash(credentials.credentials) if credentials else ""
        account = accounts.owner(login) if accounts else None
        if account is None:
            raise LoginRequired("Log in first")
        return login, account

    return logged_in


def account_router(
    accounts: Accounts | None,
    spaces: Spaces,
    store: Store | None,
    logged_in: Callable[..., tuple[str, str]],
    *,
    registration: bool,
    max_accounts: int,
    checklists: bool = False,
) -> APIRouter:
    """Build the routes under `/v1/auth`, `/v1/me` and `/v1/workspace`.

    store holds workspaces that earlier versions saved under a key. Without accounts,
    registration and login report storage_unavailable. checklists tells clients that the
    service has a language model for them.
    """
    router = APIRouter(prefix="/v1")
    checks = asyncio.BoundedSemaphore(MAX_PASSWORD_CHECKS)
    addresses = LoginThrottle(attempts=ADDRESS_ATTEMPTS)
    registrations = LoginThrottle(attempts=ADDRESS_REGISTRATIONS, window=3600)
    usernames = LoginThrottle()
    # Separate keys, so a stolen login cannot pause the logins of its account.
    confirmations = LoginThrottle()
    old_keys = LoginThrottle()
    moving = Lock()
    Owner = Annotated[tuple[str, str], Depends(logged_in)]

    @asynccontextmanager
    async def password_check() -> AsyncIterator[None]:
        # Wait on the event loop. Waiting logins must not occupy the worker threads
        # that other requests need.
        try:
            async with asyncio.timeout(LOGIN_WAIT_SECONDS):
                await checks.acquire()
        except TimeoutError:
            raise Busy("Too many logins at once. Retry shortly.") from None
        try:
            yield
        finally:
            checks.release()

    def count(throttle: LoginThrottle, key: str) -> None:
        if seconds := throttle.wait(key):
            raise TooManyAttempts(seconds)

    def info(account: str) -> AccountInfo:
        username = accounts.username(account)
        if username is None:
            raise LoginRequired("Log in first")
        try:
            spaces.owned(account)
        except WorkspaceRequired:
            return AccountInfo(username=username, workspace=False)
        return AccountInfo(username=username, workspace=True)

    @router.get("/auth", tags=["account"])
    def options() -> AuthOptions:
        """Report whether this service offers accounts, registration and checklists."""
        return AuthOptions(
            accounts=accounts is not None,
            registration=accounts is not None and registration,
            terms_version=TERMS_VERSION,
            checklists=accounts is not None and checklists,
        )

    @router.post("/auth/register", status_code=201, tags=["account"], responses=LIMITED)
    async def register(data: LoginRequest, request: Request) -> Login:
        """Create an account and return its first login token.

        A username has 3 to 32 characters from a-z, 0-9, '.', '_' and '-'. A password
        has 12 to 128 characters. Nothing else is stored until the user accepts the
        storage notice with `PUT /v1/workspace`. Without that, the account is deleted
        when its first login ends.
        """
        if accounts is None:
            raise StorageUnavailable("Accounts are disabled")
        if not registration:
            raise RegistrationClosed("Registration is closed. Ask the operator for an account.")
        try:
            check_new_account(data.username, data.password)
        except ValueError as exc:
            raise InvalidInput(str(exc)) from None
        count(registrations, address(request))

        def create() -> str | None:
            accounts.add(data.username, data.password, limit=max_accounts, lifetime=LOGIN_SECONDS)
            return accounts.login(data.username, data.password)

        async with password_check():
            try:
                token = await run_in_threadpool(create)
            except AccountExists:
                raise Conflict("This username is taken") from None
            except AccountsFull:
                raise StorageUnavailable("This service takes no further accounts") from None
        if token is None:  # The operator disabled the account in the meantime.
            raise InvalidCredentials("Wrong username or password")
        return Login(token=token, expires_in=LOGIN_SECONDS)

    @router.post("/auth/login", tags=["account"], responses=LIMITED)
    async def login(data: LoginRequest, request: Request) -> Login:
        """Exchange a username and password for a login token.

        Send the token as the bearer credential of all other requests.
        """
        if accounts is None:
            raise StorageUnavailable("Accounts are disabled")
        # Count the address before waiting, so one client cannot fill the queue.
        count(addresses, address(request))
        username = normalize_username(data.username)
        async with password_check():
            count(usernames, username)
            token = await run_in_threadpool(accounts.login, username, data.password)
        if token is None:
            raise InvalidCredentials("Wrong username or password")
        usernames.clear(username)
        return Login(token=token, expires_in=LOGIN_SECONDS)

    @router.post("/auth/logout", status_code=204, tags=["account"])
    def logout(owner: Owner) -> Response:
        """End this login; other logins of the account continue."""
        accounts.logout(owner[0])
        return Response(status_code=204)

    @router.get("/me", tags=["account"])
    def me(owner: Owner) -> AccountInfo:
        """Return the username and whether the account has a stored workspace."""
        return info(owner[1])

    @router.delete("/me", status_code=204, tags=["account"], responses=LIMITED)
    async def close_account(data: PasswordConfirmation, owner: Owner) -> Response:
        """Delete the account, its logins and its stored workspace after a password check."""
        account = owner[1]
        async with password_check():
            count(confirmations, account)
            closed = await run_in_threadpool(accounts.close, account, data.password)
        if not closed:
            raise InvalidCredentials("Wrong password")
        await run_in_threadpool(spaces.forget, account)
        return Response(status_code=204)

    @router.put("/workspace", tags=["account"])
    def accept(data: StorageConsent, owner: Owner) -> Board:
        """Accept the storage notice and create the workspace, or keep the existing one."""
        if data.terms_version != TERMS_VERSION:
            raise Conflict("The storage notice changed. Reload the page and read it again.")
        space = spaces.create(owner[1], data.terms_version)
        with space.use():
            return space.view()

    @router.delete("/workspace", status_code=204, tags=["account"])
    def delete_workspace(owner: Owner) -> Response:
        """Delete all stored content and the calendar link; keep the account."""
        spaces.delete(owner[1])
        return Response(status_code=204)

    @router.post("/workspace/import", tags=["account"], responses=LIMITED)
    def import_workspace(data: WorkspaceKey, owner: Owner) -> Board:
        """Move a workspace that an earlier version saved under a key to this account.

        The account must have accepted the storage notice and have neither tasks nor a
        calendar link. Profile fields that the account already has stay. The calendar path
        stays the same, and the old copy is deleted.
        """
        space = spaces.owned(owner[1])
        count(old_keys, owner[1])
        with moving:
            key_hash = token_hash(data.key)
            row = store.load(key_hash) if store else None
            if row is None:
                raise NotFound("Unknown or expired workspace key")
            feed, state = row
            board = spaces.adopt(space, state, feed)
            try:
                store.delete(key_hash)
            except (sqlite3.Error, OSError) as exc:
                log_storage_failure(exc)  # The old copy still ends with its retention.
        old_keys.clear(owner[1])
        return board

    return router
