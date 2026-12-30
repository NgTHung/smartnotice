"""Check the requirement checklist with invented notices and model answers."""

import copy
import json
from datetime import date

import pytest
from smartnotice.app.checklist import (
    attach,
    build_messages,
    build_request,
    checklist_label,
    parse_draft,
    profile_answers,
    qualifies,
)
from smartnotice.app.contracts import Basis, Checklist, Decision, Question, Student, Task
from smartnotice.app.decisions import LightGBMAdapter, assess
from smartnotice.schemas import Span

TEXT = (
    "Menu: sinh viên Khoa CNTT\n"
    "Nộp hồ sơ. Đối tượng: sinh viên Khoa CNTT, khóa 2022 trở về sau, không bị kỷ luật."
)
AUDIENCE = ["sinh viên Khoa CNTT, khóa 2022 trở về sau"]
CONDITION = ["không bị kỷ luật"]
GOOD = {
    "items": [
        {
            "id": "a",
            "quote": "sinh viên Khoa CNTT",
            "question": "Bạn thuộc Khoa CNTT?",
            "expects": "yes",
            "profile": None,
        },
        {
            "id": "b",
            "quote": "khóa 2022 trở về sau",
            "question": "Bạn nhập học từ năm 2022?",
            "expects": "yes",
            "profile": {"cohort_min": 2022},
        },
        {
            "id": "c",
            "quote": "không bị kỷ luật",
            "question": "Bạn có đang bị kỷ luật không?",
            "expects": "no",
            "profile": None,
        },
    ],
    "routes": [["a", "b", "c"]],
}
ASK = Question(field="applies", prompt="Việc này có áp dụng cho bạn không?")


def spans(text, **labels):
    """Return one span per phrase, taken from its last occurrence."""
    found = []
    for label, phrases in labels.items():
        for phrase in phrases:
            start = text.rindex(phrase)
            found.append(
                Span(
                    span_id=f"s{len(found)}",
                    label=label,
                    text=phrase,
                    start=start,
                    end=start + len(phrase),
                )
            )
    return found


def make_task(text=TEXT, audience=AUDIENCE, conditions=CONDITION, **changes) -> Task:
    """Return an unclear web task whose question asks whether it applies."""
    values = {
        "id": "a1" * 10,
        "version": 1,
        "source": "web",
        "stream": "secret-stream",
        "doc_id": "d0" * 10,
        "reference_date": date(2026, 12, 1),
        "text": text,
        "spans": spans(text, ACTION=["Nộp hồ sơ"], AUDIENCE=audience, CONDITION=conditions),
        "arguments": [],
        "event_text": text,
        "synthetic": True,
        "privacy_review_required": True,
        "extractor": "test",
        "action": "Nộp hồ sơ",
        "audience": audience,
        "channel": [],
        "conditions": conditions,
        "documents": [],
        "inferred": False,
        "decision": Decision(label="UNCLEAR", provider="lightgbm"),
        "question": ASK,
    }
    return Task(**values | changes)


def basis(source="web", text="Đối tượng: sinh viên năm cuối"):
    return Basis(
        source=source,
        doc_id="b0" * 10,
        text=text,
        spans=spans(text, AUDIENCE=["sinh viên năm cuối"]),
    )


def draft(task=None, content=GOOD):
    return parse_draft(json.dumps(content), build_request(task or make_task()))


def checklist(content=GOOD, **changes) -> Checklist:
    return attach(make_task(), draft(content=content), "model").model_copy(update=changes)


def test_accepts_plain_and_fenced_json():
    request = build_request(make_task())
    plain = json.dumps(GOOD, ensure_ascii=False)
    parsed = parse_draft(plain, request)
    assert [item.id for item in parsed.items] == ["a", "b", "c"]
    assert parsed.routes == [["a", "b", "c"]]
    assert parse_draft(f"```json\n{plain}\n```\n", request) == parsed
    assert parse_draft(f"```\n{plain}\n```", request) == parsed


def changed(path, value):
    """Return GOOD with one value replaced."""
    content = copy.deepcopy(GOOD)
    target = content
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return content


def repeated(count):
    item = GOOD["items"][0]
    items = [item | {"id": f"i{n}"} for n in range(count)]
    return {"items": items, "routes": [[i["id"] for i in items]]}


DEFECTS = {
    "extra key": GOOD | {"label": "APPLIES"},
    "extra item key": changed(["items", 0, "label"], "APPLIES"),
    "no items": {"items": [], "routes": [["a"]]},
    "too many items": repeated(13),
    "no routes": GOOD | {"routes": []},
    "too many routes": GOOD | {"routes": [["a", "b", "c"]] * 7},
    "repeated ID": changed(["items", 1, "id"], "a"),
    "bad ID": changed(["items", 0, "id"], "A b"),
    "changed quote": changed(["items", 0, "quote"], "sinh viên khoa CNTT"),
    "unknown ID in a route": GOOD | {"routes": [["a", "b", "c", "x"]]},
    "unused item": GOOD | {"routes": [["a", "b"]]},
    "repeated ID in a route": GOOD | {"routes": [["a", "a", "b", "c"]]},
    "empty route": GOOD | {"routes": [["a", "b", "c"], []]},
    "uncovered condition": {"items": GOOD["items"][:2], "routes": [["a", "b"]]},
    "unknown major": changed(["items", 0, "profile"], {"majors": ["XYZ"]}),
    "other major": changed(["items", 0, "profile"], {"majors": ["OTHER"]}),
    "unknown program": changed(["items", 0, "profile"], {"programs": ["XYZ"]}),
    "two fields": changed(["items", 1, "profile"], {"cohort_min": 2022, "majors": ["CNTT"]}),
    "empty rule": changed(["items", 1, "profile"], {}),
    "list and bound": changed(["items", 1, "profile"], {"cohorts": [2022], "cohort_min": 2022}),
    "short cohort": changed(["items", 1, "profile"], {"cohort_min": 22}),
    "long question": changed(["items", 0, "question"], "a" * 201),
    "blank question": changed(["items", 0, "question"], "  "),
    "line break": changed(["items", 0, "question"], "Bạn\nthuộc Khoa CNTT?"),
    "link": changed(["items", 0, "question"], "Xem HTTPS://a.example"),
    "bare link": changed(["items", 0, "question"], "Xem www.a.example"),
    "unknown answer": changed(["items", 0, "expects"], "unsure"),
}


@pytest.mark.parametrize("name", DEFECTS)
def test_refuses_a_defective_draft(name):
    with pytest.raises(ValueError) as caught:
        draft(content=DEFECTS[name])
    message = str(caught.value)
    assert "CNTT" not in message and "example" not in message and "XYZ" not in message


@pytest.mark.parametrize("content", ["", "{", "null", "[]", "Đây là câu hỏi: {}"])
def test_refuses_an_answer_that_is_not_the_object(content):
    with pytest.raises(ValueError):
        parse_draft(content, build_request(make_task()))


@pytest.mark.parametrize(
    ("expects", "rule", "kept"),
    [
        ("no", {"statuses": ["on_leave"]}, False),
        ("no", {"cohort_max": 2021}, False),
        ("no", {"excluded_statuses": ["on_leave"]}, True),
        ("no", {"statuses": ["active"], "excluded_statuses": ["on_leave"]}, False),
        ("yes", {"statuses": ["active"]}, True),
    ],
)
def test_a_rule_that_could_be_inverted_is_dropped(expects, rule, kept):
    # A model can describe the excluded students instead of those who qualify.
    content = copy.deepcopy(GOOD)
    content["items"][2] |= {"expects": expects, "profile": rule}
    item = draft(content=content).items[2]
    assert (item.profile is not None) == kept


def test_twelve_items_and_six_routes_are_accepted():
    content = repeated(12)
    content["items"][11]["quote"] = "không bị kỷ luật"
    content["routes"] = content["routes"] * 6
    assert len(draft(content=content).items) == 12


def test_any_occurrence_of_a_quote_covers_the_span():
    task = make_task(audience=["sinh viên Khoa CNTT"])
    assert TEXT.index("sinh viên Khoa CNTT") < task.spans[1].start
    item = attach(task, draft(task), "model").items[0]
    assert item.start == task.spans[1].start


def test_only_web_notices_qualify():
    assert qualifies(make_task())
    assert qualifies(make_task(basis=[basis()]))
    assert not qualifies(make_task(source="email"))
    for source in ("email", None):
        assert not qualifies(make_task(basis=[basis(), basis(source)]))


def test_a_pending_profile_question_or_a_firm_label_does_not_qualify():
    assert not qualifies(make_task(question=Question(field="cohort", prompt="?")))
    assert not qualifies(make_task(decision=Decision(label="APPLIES", provider="lightgbm")))
    assert not qualifies(make_task(audience=[], conditions=[]))
    assert qualifies(make_task(question=None, confirmation="unsure"))


def test_the_request_uses_the_action_of_the_web_notice():
    messages = build_messages(build_request(make_task(action="Thư riêng của An")))
    content = "\n".join(m["content"] for m in messages)
    assert "Thư riêng" not in content and '"Nộp hồ sơ"' in content


def test_the_request_holds_the_whole_notices_and_no_id():
    task = make_task(basis=[basis()])
    request = build_request(task)
    assert [n.text for n in request.notices] == [TEXT, task.basis[0].text]
    content = json.loads(build_messages(request)[-1]["content"])
    assert content["notices"][0]["text"] == TEXT
    assert content["notices"][0]["AUDIENCE"] == AUDIENCE
    assert content["notices"][0]["CONDITION"] == CONDITION
    dumped = json.dumps(build_messages(request), ensure_ascii=False)
    for private in (task.id, task.stream, task.doc_id, task.basis[0].doc_id):
        assert private not in dumped


def test_the_prompt_lists_the_known_codes():
    system = build_messages(build_request(make_task()))[0]["content"]
    assert "majors (CNTT, HOA_HOC, KTMT, TCNH, TTNT)" in system
    assert "TCTA" in system and "_CODES" not in system and "OTHER" not in system


def test_attach_locates_quotes_in_every_notice():
    task = make_task(basis=[basis()])
    content = copy.deepcopy(GOOD)
    final = {"id": "d", "quote": "sinh viên năm cuối", "question": "Bạn là sinh viên năm cuối?"}
    content["items"].append(final | {"expects": "yes", "profile": None})
    content["routes"][0].append("d")
    made = attach(task, draft(task, content), "model")
    texts = {task.doc_id: task.text, task.basis[0].doc_id: task.basis[0].text}
    assert [item.doc_id for item in made.items] == [task.doc_id] * 3 + [task.basis[0].doc_id]
    for item in made.items:
        assert texts[item.doc_id][item.start : item.end] == item.quote
    assert (made.answers, made.submitted, made.model) == ({}, False, "model")


def test_attach_carries_only_identical_items():
    old = checklist(answers={"a": "yes", "c": "no"}, submitted=True, outdated=True)
    content = changed(["items", 2, "question"], "Bạn có từng bị kỷ luật không?")
    # The model can choose other IDs for the same items.
    content["items"][0]["id"], content["routes"] = "z", [["z", "b", "c"]]
    task = make_task(checklist=old)
    made = attach(task, draft(task, content), "model")
    assert (made.answers, made.submitted, made.outdated) == ({"z": "yes"}, False, False)
    assert made.id != old.id


def test_profile_answers_a_rule():
    made = checklist()
    assert profile_answers(made, Student(cohort=2023)) == {"b": "yes"}
    assert profile_answers(made, Student(cohort=2021)) == {"b": "no"}
    assert profile_answers(made, Student(major="CNTT")) == {}


@pytest.mark.parametrize(("status", "answer"), [("active", "no"), ("suspended", "yes")])
def test_an_excluded_status_answers_as_expected(status, answer):
    made = checklist(changed(["items", 2, "profile"], {"excluded_statuses": ["suspended"]}))
    assert profile_answers(made, Student(status=status)) == {"c": answer}


@pytest.mark.parametrize(
    ("answers", "label"),
    [
        ({"a": "yes", "c": "no"}, "APPLIES"),
        ({"a": "no"}, "NOT_APPLIES"),
        ({"a": "unsure", "c": "yes"}, "NOT_APPLIES"),
        ({"a": "yes", "c": "unsure"}, "UNCLEAR"),
        ({"a": "yes"}, "UNCLEAR"),
        ({}, "UNCLEAR"),
    ],
)
def test_every_item_of_a_route_is_needed(answers, label):
    assert checklist_label(checklist(answers=answers), Student(cohort=2023)) == label


@pytest.mark.parametrize(
    ("answers", "label"),
    [
        ({"a": "no", "c": "no"}, "APPLIES"),
        ({"a": "no", "c": "yes"}, "NOT_APPLIES"),
        ({"a": "no"}, "UNCLEAR"),
    ],
)
def test_routes_are_alternatives(answers, label):
    made = checklist(answers=answers, routes=[["a"], ["c"]])
    assert checklist_label(made, Student()) == label


def test_the_student_overrides_the_profile():
    answers = {"a": "yes", "b": "yes", "c": "no"}
    assert checklist_label(checklist(answers=answers), Student(cohort=2021)) == "APPLIES"
    unsure = checklist(answers=answers | {"b": "unsure"})
    assert checklist_label(unsure, Student(cohort=2021)) == "UNCLEAR"


def judged(made, **changes):
    model = LightGBMAdapter(lambda row: (0.1, 0.1, 0.8))
    return assess(make_task(checklist=made, **changes), Student(cohort=2023), model)


def test_assess_uses_only_a_submitted_checklist():
    answers = {"a": "yes", "c": "no"}
    for unused in ({"submitted": False}, {"submitted": True, "outdated": True}):
        task = judged(checklist(answers=answers, **unused))
        assert (task.decision.provider, task.prediction) == ("lightgbm", None)
        assert task.question.field == "applies"
    task = judged(checklist(answers=answers, submitted=True))
    assert (task.decision.label, task.decision.provider) == ("APPLIES", "student-checklist")
    assert (task.prediction.provider, task.question) == ("lightgbm", None)
    task = judged(checklist(answers={"a": "yes"}, submitted=True))
    assert (task.decision.label, task.decision.provider) == ("UNCLEAR", "lightgbm")


def test_a_direct_answer_outranks_the_checklist():
    made = checklist(answers={"a": "yes", "c": "no"}, submitted=True)
    task = judged(made, confirmation="no")
    assert (task.decision.label, task.decision.provider) == ("NOT_APPLIES", "student")
    assert judged(made, confirmation="unsure").decision.label == "APPLIES"
