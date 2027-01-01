"""Call the private SmartNotice Space only for explicitly selected web imports."""

import json
import os
import re
from datetime import date
from time import monotonic

import httpx
from smartnotice.schemas import Annotation, Argument, Event, Notice, Span

from .errors import InvalidInput, ModelUnavailable

_ENDPOINT = "https://phattruong344-smartnotice.hf.space/gradio_api/call/extract"


class SpaceError(RuntimeError):
    """Signal an unavailable or invalid upstream response without exposing input."""


def _request(client: httpx.Client, notice: Notice) -> dict:
    reference = notice.reference_date
    response = client.post(
        _ENDPOINT, json={"data": [notice.text, reference.isoformat() if reference else ""]}
    )
    response.raise_for_status()
    key = response.json()["event_id"]
    if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", key):
        raise SpaceError
    deadline = monotonic() + 120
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
                (payload,) = json.loads(line[5:])
                return payload
    raise SpaceError


def _annotation(notice: Notice, payload: dict) -> Annotation:
    spans = {}
    events = []
    for row in payload["events"]:
        evidence = set()
        arguments = []
        linked = set()
        for index, item in enumerate([row["action"], *row["arguments"]]):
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
            interpretation = (
                (item["role"], item["date"], item["inferred_year"]) if label == "TIME" else None
            )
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
            elif label == "TIME":
                value = item["date"]
                arguments.append(
                    Argument(
                        span_id=sid,
                        role=item["role"],
                        normalized_date=date.fromisoformat(value) if value else None,
                        inferred=item["inferred_year"],
                    )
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
    return Annotation(
        doc_id=notice.doc_id,
        annotator_id="bamibert-space",
        spans=list(spans.values()),
        events=events,
    )


def configured() -> bool:
    """Return whether the server has a nonempty Space credential."""
    return bool(os.getenv("SMARTNOTICE_HF_TOKEN", "").strip())


def extract_bamibert(notice: Notice) -> Annotation:
    """Submit prepared web text and reference date. Reject email and invalid offsets.

    Raise InvalidInput for unsupported inputs and SpaceError on upstream failures.
    """
    if notice.source_type != "web" or len(notice.text) > 12000:
        raise InvalidInput("Expected web text up to 12000 characters")
    token = os.getenv("SMARTNOTICE_HF_TOKEN", "").strip()
    if not token:
        raise ModelUnavailable("BamiBERT is not configured on this server.")
    try:
        with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=45) as client:
            return _annotation(notice, _request(client, notice))
    except httpx.HTTPError as exc:
        raise SpaceError from exc
