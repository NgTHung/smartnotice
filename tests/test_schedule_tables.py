"""Synthetic schedule tables in the layout that parse_html gives a header without th."""

from datetime import date

import pytest
from smartnotice.app.bamibert import _annotation
from smartnotice.app.contracts import Edit, WebInput
from smartnotice.app.decisions import demo_decision
from smartnotice.app.extraction import prepare_input, run_extractor
from smartnotice.app.timeline import Timeline
from smartnotice.parsers.html import parse_html

INTRO = "Phòng Đào tạo thông báo đến sinh viên chương trình mẫu."
HEADER = ("Từ 9h ngày", "Đến 21h ngày", "Khóa học", "Nội dung thực hiện", "Ngành được đăng ký")
FIRST = ("10/12/2026", "11/12/2026", "K26 và K24 về trước", "ĐKHP", "Tất cả")
SECOND = ("05/01/2027", "06/01/2027", "K2025", "ĐKHP", "Tất cả")
ADJUST = ("07/01/2027", "08/01/2027", "Tất cả", "Điều chỉnh ĐKHP", "Tất cả")


def line(cells):
    return "; ".join(f"Cột {i}: {cell}".rstrip() for i, cell in enumerate(cells, 1))


def page(*rows, header=HEADER, intro=INTRO):
    return "\n".join([intro, "", line(header), *map(line, rows), "", "Liên hệ Phòng Đào tạo."])


def prepared(text):
    data = WebInput(kind="web", stream="course", text=text, reference_date=date(2026, 11, 26))
    return prepare_input(data, synthetic=True)


def extracted(text, *events):
    """Run the host adapter on (action, [(text, label, role)]) model predictions.

    An action or argument is a text, or a (text, occurrence) pair.
    """
    notice = prepared(text)

    def span(value, label):
        value, skip = value if isinstance(value, tuple) else (value, 0)
        start = notice.text.index(value)
        for _ in range(skip):
            start = notice.text.index(value, start + 1)
        return dict(start=start, end=start + len(value), label=label, text=value)

    payload = {
        "events": [
            dict(
                action=span(action, "ACTION"),
                arguments=[
                    span(value, label)
                    | dict(role=role or label)
                    | (dict(date=None, inferred_year=False) if label == "TIME" else {})
                    for value, label, role in arguments
                ],
            )
            for action, arguments in events
        ]
    }
    return notice, run_extractor(lambda item: _annotation(item, payload), notice)


def described(annotation):
    """Return the action and the (text, role or label, date) arguments of each event."""
    spans = {span.span_id: span for span in annotation.spans}
    return [
        (
            spans[event.action_span_id].text,
            [
                (spans[a.span_id].text, a.role or spans[a.span_id].label, a.normalized_date)
                for a in event.arguments
            ],
        )
        for event in annotation.events
    ]


def test_each_row_becomes_one_event_without_model_predictions():
    _, annotation = extracted(page(FIRST, SECOND, ADJUST))
    assert described(annotation) == [
        (
            "ĐKHP",
            [
                ("10/12/2026", "START", date(2026, 12, 10)),
                ("11/12/2026", "DEADLINE", date(2026, 12, 11)),
                ("K26 và K24 về trước", "AUDIENCE", None),
            ],
        ),
        (
            "ĐKHP",
            [
                ("05/01/2027", "START", date(2027, 1, 5)),
                ("06/01/2027", "DEADLINE", date(2027, 1, 6)),
                ("K2025", "AUDIENCE", None),
            ],
        ),
        (
            "Điều chỉnh ĐKHP",
            [
                ("07/01/2027", "START", date(2027, 1, 7)),
                ("08/01/2027", "DEADLINE", date(2027, 1, 8)),
            ],
        ),
    ]


def test_the_header_is_evidence_because_only_it_states_the_clock_times():
    notice, annotation = extracted(page(FIRST, SECOND))
    sentences = {sentence.sentence_id: sentence.text for sentence in notice.sentences}
    evidence = [sentences[sid] for sid in annotation.events[1].evidence_sentence_ids]
    assert evidence == [line(HEADER), line(SECOND)]


def test_a_header_split_by_inline_tags_is_read_from_html():
    html = (
        "<table><tr><td><strong>Từ 9h ngày</strong></td>"
        "<td><strong>Đến 21h n</strong><strong>gày</strong></td>"
        "<td><strong>Nội dung thực hiện</strong></td></tr>"
        "<tr><td>10/12/2026</td><td>11/12/2026</td><td>ĐKHP</td></tr></table>"
    )
    _, annotation = extracted(parse_html(html))
    ((action, arguments),) = described(annotation)
    assert (action, [a[2] for a in arguments]) == (
        "ĐKHP",
        [date(2026, 12, 10), date(2026, 12, 11)],
    )


@pytest.mark.parametrize(
    ("start", "end", "first", "last"),
    [
        ("Từ", "Đến", "9h 28/08/2025", "21h ngày 29/08/2025"),
        ("Từ ngày", "Đến ngày", "09g00, 28/08/2025", "21g00, 29/08/2025"),
    ],
)
def test_dates_with_clock_times_resolve(start, end, first, last):
    header = (start, end, "Nội dung thực hiện", "Khóa")
    _, annotation = extracted(page((first, last, "ĐKHP Đợt 1", "K2024"), header=header))
    ((_, arguments),) = described(annotation)
    assert [a[2] for a in arguments] == [date(2025, 8, 28), date(2025, 8, 29), None]


def test_a_row_replaces_model_dates_and_keeps_details_from_the_prose():
    audience = ("sinh viên chương trình mẫu", "AUDIENCE", None)
    _, annotation = extracted(
        page(FIRST, SECOND),
        (
            "ĐKHP",
            [
                audience,
                ("10/12/2026", "TIME", "START"),
                ("11/12/2026", "TIME", "START"),
                ("Phòng Đào tạo", "CHANNEL", None),
            ],
        ),
        ("Liên hệ", []),
    )
    first, second, contact = described(annotation)
    # The channel belongs to the first row only. The audience introduces the whole table.
    assert [a[:2] for a in first[1]] == [
        ("10/12/2026", "START"),
        ("11/12/2026", "DEADLINE"),
        ("K26 và K24 về trước", "AUDIENCE"),
        ("sinh viên chương trình mẫu", "AUDIENCE"),
        ("Phòng Đào tạo", "CHANNEL"),
    ]
    assert [a[:2] for a in second[1]] == [
        ("05/01/2027", "START"),
        ("06/01/2027", "DEADLINE"),
        ("K2025", "AUDIENCE"),
        ("sinh viên chương trình mẫu", "AUDIENCE"),
    ]
    assert contact == ("Liên hệ", [])


def test_a_restriction_on_majors_is_kept():
    row = (*FIRST[:4], "Tất cả các ngành (Trừ Toán)")
    _, annotation = extracted(page(row))
    ((_, arguments),) = described(annotation)
    assert ("Tất cả các ngành (Trừ Toán)", "AUDIENCE", None) in arguments


@pytest.mark.parametrize(
    ("header", "row"),
    [
        pytest.param(HEADER, FIRST[1:], id="a merged cell shifts the columns"),
        pytest.param(HEADER, ("", "", "", "ĐKHP", "Tất cả"), id="no dates"),
        pytest.param(HEADER, (*FIRST[:3], "", "Tất cả"), id="no action"),
        pytest.param(HEADER, ("25/08/2026", "25/08/2025", *FIRST[2:]), id="reversed dates"),
        pytest.param(HEADER, ("Đợt 1", "Đợt 2", *FIRST[2:]), id="unreadable dates"),
        pytest.param(("Ngày", *HEADER[1:]), FIRST, id="another kind of table"),
    ],
)
def test_an_unreadable_row_keeps_the_model_prediction(header, row):
    text = page(row, header=header)
    _, annotation = extracted(text, ("Tất cả", []))
    assert described(annotation) == [("Tất cả", [])]


def test_text_between_tables_ends_the_header():
    text = page(FIRST) + "\n" + line(SECOND)
    _, annotation = extracted(text)
    assert len(annotation.events) == 1


def tracker_of(*pages):
    tracker = Timeline(demo_decision)
    for text in pages:
        commit(tracker, text)
    return tracker


def commit(tracker, text, *events):
    notice, annotation = extracted(text, *events)
    tracker.commit("course", notice, annotation, remote=True)


def dates(tracker):
    return {
        ", ".join(task.audience): (task.start, task.due, task.review_dates)
        for task in tracker.events.values()
    }


def ids(tracker):
    return {", ".join(task.audience): task.id for task in tracker.events.values()}


def test_cohort_rows_become_separate_tasks_with_their_own_dates():
    assert dates(tracker_of(page(FIRST, SECOND))) == {
        "K26 và K24 về trước": (date(2026, 12, 10), date(2026, 12, 11), []),
        "K2025": (date(2027, 1, 5), date(2027, 1, 6), []),
    }


def test_a_moved_row_revises_only_its_cohort():
    tracker = tracker_of(page(FIRST, SECOND))
    before = ids(tracker)
    commit(tracker, page(("05/01/2027", "09/01/2027", *SECOND[2:]), FIRST))
    assert ids(tracker) == before
    assert {k: tracker.events[i].version for k, i in before.items()} == {
        "K26 và K24 về trước": 1,
        "K2025": 2,
    }
    assert dates(tracker)["K2025"][1] == date(2027, 1, 9)


def test_replacing_the_only_cohort_does_not_transfer_completion():
    tracker = tracker_of(page(FIRST))
    (old,) = tracker.events.values()
    tracker.edit(old.id, Edit(version=old.version, status="done"))
    commit(tracker, page(SECOND))
    current = tracker.events[ids(tracker)["K2025"]]
    assert current.id != old.id
    assert current.status == "open"
    assert tracker.events[old.id].status == "done"
    assert tracker.events[old.id].audience == [FIRST[2]]
    commit(tracker, page(("15/12/2026", "16/12/2026", *FIRST[2:])))
    assert ids(tracker) == {FIRST[2]: old.id, "K2025": current.id}


def test_a_cohort_keeps_its_task_when_other_rows_come_and_go():
    tracker = tracker_of(page(SECOND))
    original = ids(tracker)["K2025"]
    commit(tracker, page(FIRST, SECOND))
    both = ids(tracker)
    assert both["K2025"] == original and len(both) == 2
    commit(tracker, page(("12/12/2026", "13/12/2026", *FIRST[2:])))
    assert ids(tracker) == both
    assert dates(tracker)["K26 và K24 về trước"][0] == date(2026, 12, 12)


@pytest.mark.parametrize("wording", ["K25", "Khóa 2025", "2025"])
def test_another_spelling_of_a_cohort_is_the_same_task(wording):
    tracker = tracker_of(page(FIRST, SECOND))
    before = set(ids(tracker).values())
    commit(tracker, page(FIRST, (*SECOND[:2], wording, *SECOND[3:])))
    assert set(ids(tracker).values()) == before


def test_a_task_saved_without_a_cohort_continues_as_the_first_row():
    tracker = Timeline(demo_decision)
    commit(tracker, "ĐKHP trước ngày 01/12/2026.", ("ĐKHP", []))
    (saved,) = tracker.events
    commit(tracker, page(FIRST, SECOND))
    assert len(tracker.events) == 2
    assert tracker.events[saved].audience == ["K26 và K24 về trước"]


def test_prose_naming_the_action_keeps_its_own_task():
    text = page(FIRST, SECOND, intro="ĐKHP qua mạng.")
    tracker = Timeline(demo_decision)
    commit(tracker, text, ("ĐKHP", []))
    (prose,) = (i for i, task in tracker.events.items() if not task.audience)
    assert len(tracker.events) == 3
    commit(tracker, text + " ", ("ĐKHP", []))
    assert len(tracker.events) == 3 and not tracker.events[prose].audience


def test_rows_for_the_same_cohort_still_ask_for_a_date_review():
    other = ("20/12/2026", "21/12/2026", *FIRST[2:])
    (task,) = tracker_of(page(FIRST, other)).events.values()
    assert task.review_dates == ["due", "start"]
