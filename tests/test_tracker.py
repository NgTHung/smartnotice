"""Exercise the public tracker contract with invented notices only."""

import base64
import json
from pathlib import Path

import pytest
from boards import expand
from fastapi.testclient import TestClient
from smartnotice.app import spaces
from smartnotice.app.api import create_app
from smartnotice.app.decisions import LightGBMAdapter

TEXT = "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo"


def _session(client, demo=False):
    response = client.post("/v1/demo", json={"empty": not demo})
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["token"]}


@pytest.fixture
def client():
    with TestClient(create_app()) as api:
        api.headers.update(_session(api))
        yield api


def _post(client, text=TEXT, stream="course"):
    response = client.post("/v1/notices", json={"stream": stream, "kind": "web", "text": text})
    return expand(client, response)


def test_web_revision_history_and_idempotency(client):
    first = _post(client)["events"][0]
    assert first["decision"]["label"] == "UNCLEAR"
    assert first["question"]["field"] == "cohort"
    assert first["due"] == "2026-12-18"
    assert len(_post(client)["changes"]) == 1
    second = _post(client, TEXT.replace("18/", "22/").replace("K24", "K25"))
    (event,) = second["events"]
    assert first["id"] == event["id"] and event["version"] == 2
    change = second["changes"][-1]
    assert change["before"]["due"] == "2026-12-18"
    assert change["after"]["due"] == "2026-12-22"
    assert change["after"]["audience"] == ["K25"]
    assert _post(client) == second
    assert client.get("/v1/changes?after=1").json() == [change]
    assert len(_post(client, stream="another")["events"]) == 2
    assert (
        client.post(
            f"/v1/events/{first['id']}/answer",
            json={"version": 1, "field": "cohort", "value": 2024},
        ).status_code
        == 409
    )


def test_only_changed_actions_get_new_versions(client):
    source = TEXT + "\nNộp bài | K24 | Hạn 29/12/2026"
    first = _post(client, source)
    other = first["events"][1]
    edited = expand(
        client, client.patch("/v1/events/" + other["id"], json={"version": 1, "due": "2026-12-30"})
    )["events"][1]
    latest = _post(client, source.replace("18/", "22/"))
    assert latest["events"][1] == edited
    assert len(latest["changes"]) == 4
    assert latest["changes"][-1]["before"]["doc_id"] == first["events"][0]["doc_id"]


def test_bad_inputs_do_not_mutate_the_timeline_or_echo_text(client):
    before = _post(client)
    for text, code in [("private@example.invalid", 422), (TEXT + "\n" + TEXT, 409)]:
        response = client.post(
            "/v1/notices", json={"stream": "course", "kind": "web", "text": text}
        )
        assert response.status_code == code
        assert text not in response.text
    assert expand(client, client.get("/v1/timeline")) == before


def test_expired_session_cannot_be_revived(client, monkeypatch):
    now = spaces.monotonic()
    monkeypatch.setattr(spaces, "monotonic", lambda: now + spaces.IDLE_SECONDS + 1)
    assert client.get("/v1/timeline").status_code == 401


def test_lightgbm_abstention_can_survive_an_answer():
    with TestClient(create_app(predict=LightGBMAdapter(lambda row: [0.2, 0.2, 0.6]))) as api:
        api.headers.update(_session(api))
        event = _post(api)["events"][0]
        after = expand(
            api,
            api.post(
                f"/v1/events/{event['id']}/answer",
                json={"version": 1, "field": "cohort", "value": 2024},
            ),
        )["events"][0]
        assert after["decision"]["label"] == "UNCLEAR"
        assert after["question"]["field"] == "applies"
    with pytest.raises(ValueError):
        LightGBMAdapter(lambda row: [0.1, 0.2, 0.3])({})


def test_follow_up_rescores_session_and_preserves_uncertainty(client):
    board = _post(
        client, TEXT + "\nNộp hồ sơ | K23 | Hạn 10/12/2026\nGửi bài | K24 | Nếu đủ tín chỉ"
    )
    assert [row["due"] for row in board["events"]] == ["2026-12-10", "2026-12-18", None]
    event = board["events"][1]
    url = f"/v1/events/{event['id']}/answer"
    assert client.post(url, json={"version": 1, "field": "cohort", "value": 24}).status_code == 422
    answer = {"version": 1, "field": "cohort", "value": 2024}
    result = expand(client, client.post(url, json=answer))
    assert [e["decision"]["label"] for e in result["events"]] == [
        "NOT_APPLIES",
        "APPLIES",
        "UNCLEAR",
    ]
    assert [e["question"] and e["question"]["field"] for e in result["events"]] == [
        None,
        None,
        "applies",
    ]
    assert client.post(url, json=answer).status_code == 409
    assert expand(client, client.put("/v1/profile", json={}))["events"][1]["question"]


def test_injected_lightgbm_is_called_again_without_silver_features():
    calls = []

    def score(row):
        calls.append(row)
        return [0.91, 0.04, 0.05] if row["cohort"] else [0.01, 0.01, 0.98]

    with TestClient(create_app(predict=LightGBMAdapter(score))) as api:
        api.headers.update(_session(api))
        event = _post(api)["events"][0]
        assert event["decision"]["confidence"] == 0.98
        after = expand(
            api,
            api.post(
                f"/v1/events/{event['id']}/answer",
                json={"version": 1, "field": "cohort", "value": 2024},
            ),
        )["events"][0]
        assert after["decision"]["label"] == "APPLIES"
        assert [row["cohort"] for row in calls] == [None, 2024]
        assert calls[1]["audience_texts"] == ["K24"]
        assert not {"constraints", "rule_reason", "label"} & calls[1].keys()


def test_manual_edits_and_cancellation_are_auditable(client):
    event = _post(client)["events"][0]
    url = "/v1/events/" + event["id"]
    edit = {"version": 1, "due": "2026-12-20", "status": "done"}
    updated = expand(client, client.patch(url, json=edit))
    assert updated["events"][0]["status"] == "done"
    assert updated["changes"][-1]["kind"] == "edited"
    assert client.patch(url, json=edit).status_code == 409
    assert client.patch(url, json={"version": 2, "status": "cancelled"}).status_code == 200
    current = _post(client, TEXT.replace("18/", "22/"))["events"][0]
    assert current["status"] == "cancelled"
    assert current["due"] == "2026-12-22"


def test_email_requires_consent_and_uses_header_year(client):
    raw = (
        "Date: Tue, 1 Dec 2026 10:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8"
        "\r\n\r\nGửi bài | K24 | Hạn 18/12 | private@example.invalid"
    )
    payload = {"kind": "email", "stream": "mail", "eml": base64.b64encode(raw.encode()).decode()}
    assert client.post("/v1/notices", json=payload).status_code == 422
    response = client.post("/v1/notices", json=payload | {"consent_ref": "synthetic"})
    board = expand(client, response)
    assert "example.invalid" not in json.dumps(board)
    (event,) = board["events"]
    assert event["due"] == "2026-12-18" and event["inferred"]
    for span in event["spans"]:
        assert event["text"][span["start"] : span["end"]] == span["text"]


def test_sessions_are_private_and_deletable(client):
    _post(client)
    other = _session(client)
    assert not expand(client, client.get("/v1/timeline", headers=other), headers=other)["events"]
    assert client.delete("/v1/demo").status_code == 204
    assert client.get("/v1/timeline").status_code == 401
    assert client.get("/v1/timeline", headers=other).status_code == 200


def test_demo_web_and_mail_feeds_finish_without_duplicates(client):
    client.headers.update(_session(client, True))
    initial = expand(client, client.get("/v1/timeline"))
    assert {e["source"] for e in initial["events"]} == {"web", "email"}
    for source in ("web", "email"):
        url = f"/v1/watchers/{source}/poll"
        result = expand(client, client.post(url))
        assert result["changes"][-1]["kind"] == "revised"
        while source in result["pending_feeds"]:
            result = expand(client, client.post(url))
        assert expand(client, client.post(url)) == result
    # The last mail arrives in a new thread and waits as a suggested merge.
    assert len(result["events"]) == len(initial["events"]) + 1


def test_openapi_matches_export_and_static_assets(client):
    contract = Path("docs/openapi.json")
    assert client.get("/openapi.json").json() == json.loads(contract.read_text(encoding="utf-8"))
    assert "SmartNotice" in client.get("/").text
    assert client.get("/app.js").status_code == 200
