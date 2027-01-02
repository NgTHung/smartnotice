"""Pair with the tracker and deliver redacted mail over its agent API."""

import re
from typing import TypeVar

import httpx
from pydantic import ValidationError
from smartnotice.app.contracts import AgentStatus, AgentToken, MailReceipt, MailUpload, PairRequest
from smartnotice.schemas import Record

from .delivery import ServiceRefused
from .errors import AgentError, PassEnded, Unpaired

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_REFUSED = {"no_events", "invalid_input", "model_invalid_output", "conflict", "too_large"}
_WRONG_CODE = "The code is wrong or expired"
_Response = TypeVar("_Response", bound=Record)


def check_address(url: str) -> str:
    """Return a tracker origin without its trailing slash, or raise AgentError."""
    message = (
        "Enter an HTTPS service address without a path, credentials, query or fragment. "
        "HTTP is allowed only on this computer"
    )
    if not re.fullmatch(r"https?://[^/\s\\@?#\x00-\x1f\x7f-\x9f]+/?", url, re.IGNORECASE):
        raise AgentError(message)
    try:
        address = httpx.URL(url)
    except httpx.InvalidURL:
        raise AgentError(message) from None
    if (
        not address.host
        or url.rstrip("/").endswith(":")
        or (address.port is not None and not 1 <= address.port <= 65535)
        or (address.scheme == "http" and address.host not in _LOOPBACK)
    ):
        raise AgentError(message)
    return url.rstrip("/")


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "unavailable"
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code) else "unavailable"


class Service:
    """Call the tracker with a bearer token and report failures using safe codes."""

    def __init__(self, url: str, token: str = "", *, transport: httpx.BaseTransport | None = None):
        self._url = check_address(url)
        self._token = token
        self._transport = transport

    def pair(self, code: str, name: str) -> str:
        """Exchange a one-time code for a bearer token, or raise AgentError."""
        try:
            data = PairRequest(code=code, name=name)
        except ValidationError as exc:
            if exc.errors(include_input=False)[0]["loc"] == ("code",):
                raise AgentError(_WRONG_CODE) from None
            raise AgentError("Use a computer name of 1 to 40 characters without controls") from None
        try:
            return self._request("POST", "/v1/agents", AgentToken, data).token
        except PassEnded as exc:
            if exc.code == "invalid_credentials":
                raise AgentError(_WRONG_CODE) from None
            if exc.code == "too_many_attempts":
                raise AgentError("Too many attempts. Retry later") from None
            raise AgentError(f"Could not pair this computer ({exc.code})") from None

    def status(self) -> AgentStatus:
        """Return the pairing status, including any upcoming UTC deletion date."""
        return self._request("GET", "/v1/agent/status", AgentStatus, authenticated=True)

    def send(self, upload: MailUpload) -> None:
        """Require a receipt, refuse one message, or stop the current pass or command."""
        try:
            self._request("POST", "/v1/agent/notices", MailReceipt, upload, authenticated=True)
        except PassEnded as exc:
            if exc.code in _REFUSED:
                raise ServiceRefused(exc.code) from None
            raise PassEnded(exc.code, upload.reference_date) from None

    def _request(
        self,
        method: str,
        path: str,
        model: type[_Response],
        data: Record | None = None,
        *,
        authenticated: bool = False,
    ) -> _Response:
        try:
            with httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(300, connect=10),
                transport=self._transport,
            ) as client:
                response = client.request(
                    method,
                    self._url + path,
                    headers={"Authorization": f"Bearer {self._token}"} if authenticated else None,
                    json=data.model_dump(mode="json") if data is not None else None,
                )
        except (httpx.HTTPError, UnicodeError):
            raise PassEnded("unavailable") from None
        if response.is_success:
            try:
                return model.model_validate_json(response.content)
            except ValidationError:
                raise PassEnded("unavailable") from None
        code = _error_code(response) if response.is_error else "unavailable"
        if authenticated:
            if code in {"agent_revoked", "workspace_required"}:
                raise Unpaired("Pair this computer again with `smartnotice agent pair`")
            if code == "agent_outdated":
                raise AgentError("Update the agent before uploading mail")
            if code == "terms_outdated":
                raise AgentError("Accept the current storage notice in the dashboard first")
        raise PassEnded(code)
