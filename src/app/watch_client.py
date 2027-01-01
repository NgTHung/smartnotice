"""Poll selected school listings or a consent-covered local agent."""

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

import httpx
from smartnotice.agent.cli import _source as connected_source
from smartnotice.agent.cli import open_store
from smartnotice.agent.delivery import ServiceRefused, deliver
from smartnotice.agent.messages import MailUpload
from smartnotice.agent.state import AgentState

from .contracts import SchoolNotice


def poll_school(client: httpx.Client, source: str, seen: dict[str, tuple]) -> Counter[str]:
    """Import unseen revisions. Recheck server state after restart or revision rollback."""
    response = client.get(f"/v1/sources/{source}/notices")
    response.raise_for_status()
    items = [SchoolNotice.model_validate(row) for row in response.json()]
    counts: Counter[str] = Counter()
    for item in reversed(items):
        key = (item.revision, item.changed_at)
        if item.removed or seen.get(item.id) == key:
            continue
        result = client.post(f"/v1/watchers/school/{source}/{item.id}")
        if result.status_code == 404:
            continue
        if result.is_error:
            if result.status_code == 422 and result.json().get("code") == "no_events":
                counts["no_events"] += 1
            else:
                result.raise_for_status()
        else:
            counts["changed" if result.json()["changed"] else "unchanged"] += 1
        seen[item.id] = key
    return counts


def poll_mail(client: httpx.Client, path: Path, approved: str) -> Counter[str]:
    """Deliver only mail from the explicitly approved label or absolute folder path."""
    state = AgentState.load(path)
    if (
        not approved.strip()
        or state.target != approved
        or approved.casefold() in {"inbox", "[gmail]/all mail"}
    ):
        raise ValueError("Select a dedicated approved label or folder")
    # Keep delivery progress separate from the mail agent and its preview.
    scope = sha256(f"{state.connector}/{state.target}".encode()).hexdigest()[:20]
    progress = path.with_name(f"task-sync-{scope}.json")
    if progress.exists():
        keys = json.loads(progress.read_text(encoding="utf-8"))
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError("Invalid delivery progress")
        state.finished = set(keys)
    else:
        state.finished = set()

    def save() -> None:
        temporary = progress.with_suffix(".tmp")
        temporary.write_text(json.dumps(sorted(state.finished)), encoding="utf-8")
        temporary.replace(progress)

    store = open_store()

    def send(mail: MailUpload) -> None:
        response = client.post("/v1/watchers/mail/import", json=mail.model_dump(mode="json"))
        if response.status_code == 422 and response.json().get("code") == "no_events":
            raise ServiceRefused("no_events")
        response.raise_for_status()

    with connected_source(state, store) as source:
        return deliver(source, state, store.stream_key(), send, save)
