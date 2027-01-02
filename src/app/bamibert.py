"""Call BamiBERT hosts for explicitly selected web imports."""

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from time import monotonic
from urllib.parse import urlsplit

import httpx
from smartnotice.preprocessing.dates import normalize_time_evidence
from smartnotice.schemas import Annotation, Argument, Event, Notice, Span

from .contracts import BamibertHost
from .errors import InvalidInput, ModelUnavailable, WorkerUnavailable
from .extraction import MAX_TEXT
from .schedule_tables import apply_schedule_tables

SPACE_TEXT = 12000
_WORKER_URL = "SMARTNOTICE_WORKER_URL"
_WORKER_TOKEN = "SMARTNOTICE_WORKER_TOKEN"
_WORKER_UNAVAILABLE = "The BamiBERT worker is unavailable. Retry later."
_WORKER_ANSWER_SECONDS = 30
# A 16,000-character notice can yield at most 60 usable events. Allow over
# 270 KiB of JSON per event for repeated evidence and metadata.
_MAX_WORKER_RESPONSE_BYTES = 16 * 1024 * 1024
logger = logging.getLogger("uvicorn.error.bamibert")

_ENDPOINT = "https://phattruong344-smartnotice.hf.space/gradio_api/call/extract"


class SpaceError(RuntimeError):
    """Signal an unavailable or invalid upstream response without exposing input."""


def _event_payload(data: str | bytes | bytearray, *, wrapped: bool = False) -> dict:
    def reject_constant(_: str) -> None:
        raise ValueError("Expected a JSON value")

    payload = json.loads(data, parse_constant=reject_constant)
    if wrapped:
        if not isinstance(payload, list) or len(payload) != 1:
            raise ValueError("Expected one Space result")
        (payload,) = payload
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("Expected an events list")
    return payload


def _request(client: httpx.Client, notice: Notice, authorize: Callable[[], None] | None) -> dict:
    reference = notice.reference_date
    try:
        if authorize is not None:
            authorize()
        response = client.post(
            _ENDPOINT, json={"data": [notice.text, reference.isoformat() if reference else ""]}
        )
        response.raise_for_status()
        ticket = response.json()
        key = ticket.get("event_id") if isinstance(ticket, dict) else None
        if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", key):
            raise SpaceError
        deadline = monotonic() + 120
        if authorize is not None:
            authorize()
        with client.stream("GET", f"{_ENDPOINT}/{key}") as result:
            result.raise_for_status()
            event = ""
            for line in result.iter_lines():
                if monotonic() > deadline:
                    raise SpaceError
                if line.startswith("event:"):
                    event = line[6:].strip()
                    if event == "error":
                        raise SpaceError
                elif event == "complete" and line.startswith("data:"):
                    return _event_payload(line[5:], wrapped=True)
    except (httpx.HTTPError, ValueError, RecursionError) as exc:
        raise SpaceError from exc
    raise SpaceError


def _annotation(notice: Notice, payload: dict) -> Annotation:
    spans = {}
    events = []
    for row in payload["events"]:
        evidence = set()
        arguments = []
        linked = set()
        items = row["arguments"]
        if not isinstance(items, list):
            raise ValueError("Invalid BamiBERT evidence")
        for index, item in enumerate([row["action"], *items]):
            start, end, label = item["start"], item["end"], item["label"]
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(notice.text)
            ):
                raise ValueError("Invalid BamiBERT evidence")
            if notice.text[start:end] != item["text"] or (index == 0) != (label == "ACTION"):
                raise ValueError("Invalid BamiBERT evidence")
            sentence = next(
                (s for s in notice.sentences if s.start <= start and end <= s.end), None
            )
            if sentence is None:
                raise ValueError("Invalid BamiBERT evidence")
            evidence.add(sentence.sentence_id)
            # Distinct time interpretations need separate links for validation.
            interpretation = None
            if label == "TIME":
                normalized, inferred = normalize_time_evidence(item["text"], notice.reference_date)
                stated, flag = item["date"], item["inferred_year"]
                if not isinstance(stated, str | None) or type(flag) is not bool:
                    raise ValueError("Invalid BamiBERT evidence")
                # A host of another version can know fewer or more date forms, so
                # only two different readings show an invalid answer.
                if stated and normalized and (stated, flag) != (normalized.isoformat(), inferred):
                    raise ValueError("Invalid BamiBERT evidence")
                interpretation = item["role"], normalized, inferred
            key = start, end, label, interpretation
            if key not in spans:
                spans[key] = Span(
                    span_id=f"s{len(spans)}", start=start, end=end, label=label, text=item["text"]
                )
            sid = spans[key].span_id
            if index and label != "TIME" and item["role"] != label:
                raise ValueError("Invalid BamiBERT evidence")
            if sid in linked:
                continue
            linked.add(sid)
            if index == 0:
                action = sid
            elif interpretation is not None:
                role, normalized, inferred = interpretation
                arguments.append(
                    Argument(span_id=sid, role=role, normalized_date=normalized, inferred=inferred)
                )
            else:
                arguments.append(Argument(span_id=sid))
        events.append(
            Event(
                event_id=f"e{len(events)}",
                action_span_id=action,
                arguments=arguments,
                evidence_sentence_ids=[
                    s.sentence_id for s in notice.sentences if s.sentence_id in evidence
                ],
            )
        )
    annotation = Annotation(
        doc_id=notice.doc_id,
        annotator_id="bamibert-space",
        spans=list(spans.values()),
        events=events,
    )
    return apply_schedule_tables(notice, annotation)


def _worker_settings() -> tuple[str, str]:
    return os.getenv(_WORKER_URL, "").strip(), os.getenv(_WORKER_TOKEN, "").strip()


def worker_configured() -> bool:
    """Return whether the server has both worker settings."""
    return all(_worker_settings())


def space_configured() -> bool:
    """Return whether the server has a nonempty Space credential."""
    return bool(os.getenv("SMARTNOTICE_HF_TOKEN", "").strip())


def configured_hosts() -> list[BamibertHost]:
    """Return the hosts that can receive notice text, in the order of the calls."""
    hosts: list[BamibertHost] = []
    if worker_configured():
        hosts.append("worker")
    if space_configured():
        hosts.append("space")
    return hosts


def text_limit() -> int | None:
    """Return the longest prepared text the first host accepts, or None without a host."""
    if worker_configured():
        return MAX_TEXT
    return SPACE_TEXT if space_configured() else None


def check_worker_settings() -> None:
    """Raise ValueError for a missing setting, invalid worker URL or non-ASCII token."""
    url, token = _worker_settings()
    if not url and not token:
        return
    if not url:
        raise ValueError(f"Set {_WORKER_URL} to enable the worker.")
    if not token:
        raise ValueError(f"Set {_WORKER_TOKEN} to enable the worker.")
    try:
        parts = urlsplit(url)
        port = parts.port
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or (port is not None and not 1 <= port <= 65535)
            or parts.username is not None
            or parts.password is not None
            or "?" in url
            or "#" in url
        ):
            raise ValueError
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise ValueError(
            f"{_WORKER_URL} must be an HTTP or HTTPS URL "
            "with a valid port and without credentials, a query or a fragment."
        ) from None
    if not token.isascii():
        raise ValueError(f"{_WORKER_TOKEN} must be an ASCII bearer token.")


async def _worker_request(
    endpoint: httpx.URL, token: str, notice: Notice, authorize: Callable[[], None] | None
) -> dict:
    reference = notice.reference_date
    deadline = monotonic() + _WORKER_ANSWER_SECONDS
    body = bytearray()

    # Cancel socket waits too, including a stalled read after earlier chunks.
    async def check(_: httpx.Request) -> None:
        await asyncio.to_thread(authorize)

    async with (
        asyncio.timeout(_WORKER_ANSWER_SECONDS),
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"},
            timeout=httpx.Timeout(_WORKER_ANSWER_SECONDS, connect=3),
            trust_env=False,
            follow_redirects=False,
            event_hooks={"request": [check]} if authorize is not None else None,
        ) as client,
        client.stream(
            "POST",
            endpoint,
            json={
                "text": notice.text,
                "reference_date": reference.isoformat() if reference else None,
            },
        ) as response,
    ):
        response.raise_for_status()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("Unexpected worker response encoding")
        async for chunk in response.aiter_bytes():
            if monotonic() >= deadline:
                raise TimeoutError
            if len(body) + len(chunk) > _MAX_WORKER_RESPONSE_BYTES:
                raise ValueError("Worker response is too large")
            body.extend(chunk)
    return _event_payload(body)


def extract_worker(notice: Notice, *, authorize: Callable[[], None] | None = None) -> Annotation:
    """Extract from prepared text of at most 16,000 characters.

    Raise InvalidInput for longer text and WorkerUnavailable for transport,
    HTTP or response envelope failures. Invalid event evidence raises a validation error.
    When supplied, call authorize immediately before the HTTP request.
    """
    if len(notice.text) > MAX_TEXT:
        raise InvalidInput(f"Expected text up to {MAX_TEXT} characters")
    url, token = _worker_settings()
    if not url or not token:
        raise WorkerUnavailable(_WORKER_UNAVAILABLE)
    base = httpx.URL(url)
    endpoint = base.copy_with(path=f"{base.path.rstrip('/')}/v1/extract")
    try:
        payload = asyncio.run(_worker_request(endpoint, token, notice, authorize))
    except (httpx.HTTPError, TimeoutError, ValueError, RecursionError) as exc:
        reason = (
            exc.response.status_code
            if isinstance(exc, httpx.HTTPStatusError)
            else type(exc).__name__
        )
        logger.warning("bamibert: worker unavailable (%s)", reason)
        raise WorkerUnavailable(_WORKER_UNAVAILABLE) from None
    logger.info("bamibert: worker answered")
    return _annotation(notice, payload)


def extract_bamibert(notice: Notice, *, authorize: Callable[[], None] | None = None) -> Annotation:
    """Submit prepared text and reference date. Reject invalid offsets.

    Raise InvalidInput above SPACE_TEXT characters and SpaceError on upstream failures.
    When supplied, call authorize before sending the notice and before retrieving the result.
    """
    if len(notice.text) > SPACE_TEXT:
        raise InvalidInput(f"Expected text up to {SPACE_TEXT} characters")
    token = os.getenv("SMARTNOTICE_HF_TOKEN", "").strip()
    if not token:
        raise ModelUnavailable("BamiBERT is not configured on this server.")
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=45) as client:
        payload = _request(client, notice, authorize)
    logger.info("bamibert: space answered")
    return _annotation(notice, payload)
