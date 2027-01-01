"""Check Space payload comparison using invented evidence."""

import runpy
from copy import deepcopy
from pathlib import Path

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/compare_extractors.py"))
comparable_events = TOOL["_comparable_events"]


def _payloads() -> tuple[dict, dict]:
    action = {"start": 0, "end": 7, "label": "ACTION", "text": "Nộp đơn"}
    channel = {
        "start": 11,
        "end": 15,
        "label": "CHANNEL",
        "text": "khoa",
        "role": "CHANNEL",
    }
    deadline = {
        "start": 22,
        "end": 27,
        "label": "TIME",
        "text": "15/01",
        "role": "DEADLINE",
        "date": "2027-01-15",
        "inferred_year": True,
    }
    local = {
        "events": [
            {
                "action": action,
                "arguments": [channel | {"date": None, "inferred_year": False}, deadline],
            }
        ],
    }
    remote = {
        "events": [{"action": action, "arguments": [channel, deadline]}],
        "stage_one_spans": [action],
    }
    return deepcopy(local), deepcopy(remote)


def test_comparison_ignores_only_the_space_shape_difference():
    """Ignore first-stage spans and fill non-TIME defaults without editing the input."""
    local, remote = _payloads()
    original = deepcopy(remote)
    assert comparable_events(remote) == local["events"]
    assert remote == original


@pytest.mark.parametrize(
    ("argument", "field", "value"),
    [
        (0, "end", 16),
        (0, "date", "2027-01-15"),
        (1, "date", "2027-01-16"),
        (1, "inferred_year", False),
        (1, "inferred_year", None),
    ],
)
def test_comparison_preserves_evidence_and_time_differences(argument, field, value):
    """Keep evidence differences and missing TIME fields visible."""
    local, remote = _payloads()
    changed = remote["events"][0]["arguments"][argument]
    if value is None:
        del changed[field]
    else:
        changed[field] = value
    assert comparable_events(local) != comparable_events(remote)
