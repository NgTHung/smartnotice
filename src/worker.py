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
_LOCK_WAIT_SECONDS = 10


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


def _token_bytes(token: str) -> bytes:
    if not token.strip() or not token.isascii():
        raise ValueError("SMARTNOTICE_WORKER_TOKEN must be a nonempty ASCII bearer token")
    return token.encode("ascii")


def create_worker(
    extract: Callable[[str, date | None], dict], *, token: str, checkpoint: str
) -> FastAPI:
    """Build the worker with one extraction at a time and a shared bearer token.

    Pass an extractor that returns zero-based, half-open Python character offsets
    into the text as supplied and accepts a missing reference date as None.
    A caller waiting 10 seconds for a busy extractor receives HTTP 503.
    A blank or non-ASCII token raises ValueError.
    """
    return _create_worker(extract, token_bytes=_token_bytes(token), checkpoint=checkpoint)


def _create_worker(
    extract: Callable[[str, date | None], dict], *, token_bytes: bytes, checkpoint: str
) -> FastAPI:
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
    async def health() -> dict[str, str]:
        return {"checkpoint": checkpoint}

    @app.post("/v1/extract")
    def extract_notice(body: _ExtractionRequest) -> dict:
        if not lock.acquire(timeout=_LOCK_WAIT_SECONDS):
            raise HTTPException(503, "Extraction unavailable")
        try:
            return extract(body.text, body.reference_date)
        except Exception as exc:
            _logger.error("%s", origin(exc))
            raise HTTPException(503, "Extraction unavailable") from None
        finally:
            lock.release()

    return app


def serve(model: Path, host: str, port: int) -> None:
    """Load the checkpoint on CUDA and serve it on the given address and TCP port.

    Raise ValueError for a blank or non-ASCII SMARTNOTICE_WORKER_TOKEN or a model loading failure.
    """
    token_bytes = _token_bytes(os.environ.get("SMARTNOTICE_WORKER_TOKEN", "").strip())
    if find_spec("torch") is None:
        raise ValueError(_EXTRA_REQUIRED)

    try:
        from smartnotice.modeling.event_extractor import EventExtractor

        extractor = EventExtractor.load(model, device="cuda")
    except ImportError:
        raise ValueError(_EXTRA_REQUIRED) from None
    except Exception as exc:
        raise ValueError(f"Could not load the BamiBERT checkpoint ({origin(exc)})") from None

    app = _create_worker(extractor, token_bytes=token_bytes, checkpoint=extractor.checkpoint)
    print(f"SmartNotice worker on {host}:{port}, checkpoint {extractor.checkpoint}", flush=True)
    uvicorn.run(app, host=host, port=port, workers=1, access_log=False, server_header=False)
