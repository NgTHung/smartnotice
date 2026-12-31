"""Collect a board with the evidence and history of its tasks in one dictionary."""


def expand(client, response, headers=None):
    """Return the board of a response with full tasks and all their changes in order."""
    assert response.status_code == 200, response.text
    board = response.json()
    details = []
    for event in board["events"]:
        detail = client.get("/v1/events/" + event["id"], headers=headers)
        assert detail.status_code == 200, detail.text
        details.append(detail.json())
        assert {k: details[-1]["task"].get(k) for k in event.keys() - {"moved_from"}} == {
            k: v for k, v in event.items() if k != "moved_from"
        }
    changes = sorted((c for d in details for c in d["changes"]), key=lambda c: c["seq"])
    del board["changed"]
    return board | {"events": [d["task"] for d in details], "changes": changes}
