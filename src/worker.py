"""Serve local BamiBERT extraction through two authenticated HTTP routes."""

import hmac
import logging
import os
from collections.abc import Callable, Coroutine
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from typing import Annotated, Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator
from smartnotice.app.errors import origin
from starlette.exceptions import HTTPException as StarletteHTTPException

_logger = logging.getLogger(__name__)
_EXTRA_REQUIRED = "Install the bamibert extra to run the worker."


class _ExtractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=16000)]
    reference_date: date | None = None

    @field_validator("reference_date", mode="before")
    @classmethod
    def _parse_reference_date(cls, value: object) -> date | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Expected an ISO date")
        return date.fromisoformat(value)


def _invalid_request() -> JSONResponse:
    return JSONResponse({"detail": "Invalid extraction request"}, status_code=422)


def create_worker(
    extract: Callable[[str, date | None], dict], *, token: str, checkpoint: str
) -> FastAPI:
    """Build the worker with one extraction at a time and a shared bearer token.

    Pass an extractor that returns offsets into its input as supplied and accepts
    a missing reference date as None. A blank or non-ASCII token raises ValueError.
    """
    if not token.strip() or not token.isascii():
        raise ValueError("The worker needs a nonempty ASCII bearer token")

    token_bytes = token.encode("ascii")
    lock = Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    class _AuthenticatedRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            """Require the token before FastAPI can read or validate the body."""
            handler = super().get_route_handler()

            async def authenticated(request: Request) -> Response:
                authorization = request.headers.get("authorization", "").encode("latin-1")
                scheme, _, supplied = authorization.partition(b" ")
                if scheme.lower() != b"bearer" or not hmac.compare_digest(supplied, token_bytes):
                    raise HTTPException(401, "Invalid bearer token", {"WWW-Authenticate": "Bearer"})
                return await handler(request)

            return authenticated

    app.router.route_class = _AuthenticatedRoute

    @app.exception_handler(RequestValidationError)
    async def invalid_body(request: Request, exc: RequestValidationError) -> Response:
        return _invalid_request()

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 400:  # FastAPI could not decode the request body.
            return _invalid_request()
        return await http_exception_handler(request, exc)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"checkpoint": checkpoint}

    @app.post("/v1/extract")
    def extract_notice(body: _ExtractionRequest) -> dict:
        try:
            with lock:
                return extract(body.text, body.reference_date)
        except Exception as exc:
            _logger.error("%s", origin(exc))
            raise HTTPException(503, "Extraction unavailable") from None

    return app


def serve(model: Path, host: str, port: int) -> None:
    """Load the checkpoint on CUDA and serve it on the given address and TCP port.

    Raise ValueError when SMARTNOTICE_WORKER_TOKEN is blank or model loading fails.
    """
    token = os.environ.get("SMARTNOTICE_WORKER_TOKEN", "").strip()
    if not token:
        raise ValueError("Set SMARTNOTICE_WORKER_TOKEN before starting the worker")
    if find_spec("torch") is None:
        raise ValueError(_EXTRA_REQUIRED)

    try:
        from smartnotice.modeling.event_extractor import EventExtractor

        extractor = EventExtractor.load(model, device="cuda")
    except ImportError:
        raise ValueError(_EXTRA_REQUIRED) from None
    except Exception as exc:
        raise ValueError(f"Could not load the BamiBERT checkpoint ({origin(exc)})") from None

    app = create_worker(extractor, token=token, checkpoint=extractor.checkpoint)
    print(f"SmartNotice worker on {host}:{port}, checkpoint {extractor.checkpoint}", flush=True)
    uvicorn.run(app, host=host, port=port, workers=1, access_log=False, server_header=False)
