import datetime

from smartnotice.modeling.vit5_format import (
    EMPTY_TARGET,
    ParseStats,
    ResolvedEvent,
    ResolvedField,
    Window,
    build_source,
    build_windows,
    find_quote,
    gold_keys,
    linearize,
    owners,
    parse,
    resolve_document,
    scorer_row,
)
from smartnotice.schemas import Annotation, Notice

# Synthetic notice: both events share wording, so quotes repeat across sentences.
SENTENCES = (
    "Sinh viên K24 đăng ký học phần trước 20/11.",
    "Sinh viên K24 nộp học phí trước 20/11.",
    "Liên hệ qua email phòng đào tạo.",
)


def words(text: str) -> int:
    return len(text.split())


def make_notice(sentences=SENTENCES, separator="\n", reference_date=None) -> Notice:
    text = separator.join(sentences)
    rows, position = [], 0
    for index, sentence in enumerate(sentences, 1):
        start = text.index(sentence, position)
        rows.append(
            {
                "sentence_id": f"s{index}",
                "start": start,
                "end": start + len(sentence),
                "text": sentence,
            }
        )
        position = start + len(sentence)
    return Notice.model_validate(
        {
            "doc_id": "synthetic0000000001",
            "source_type": "email",
            "source_ref": "synthetic",
            "raw_sha256": "0" * 64,
            "reference_date": reference_date,
            "reference_date_origin": "email_header" if reference_date else "missing",
            "text": text,
            "sentences": rows,
            "group_id": "g1",
            "synthetic": True,
            "redaction_count": 0,
        }
    )


def span(notice, span_id, label, quote, occurrence=1):
    start = -1
    for _ in range(occurrence):
        start = notice.text.index(quote, start + 1)
    return {
        "span_id": span_id,
        "label": label,
        "start": start,
        "end": start + len(quote),
        "text": quote,
    }


def make_annotation(notice) -> Annotation:
    spans = [
        span(notice, "u1", "AUDIENCE", "Sinh viên K24"),
        span(notice, "a1", "ACTION", "đăng ký học phần"),
        span(notice, "t1", "TIME", "20/11"),
        span(notice, "u2", "AUDIENCE", "Sinh viên K24", 2),
        span(notice, "a2", "ACTION", "nộp học phí"),
        span(notice, "t2", "TIME", "20/11", 2),
        span(notice, "c1", "CHANNEL", "email phòng đào tạo"),
    ]
    events = [
        {
            "event_id": "e1",
            "action_span_id": "a1",
            "evidence_sentence_ids": ["s1"],
            "arguments": [{"span_id": "u1"}, {"span_id": "t1", "role": "DEADLINE"}],
        },
        {
            "event_id": "e2",
            "action_span_id": "a2",
            "evidence_sentence_ids": ["s2", "s3"],
            "arguments": [{"span_id": "u2"}, {"span_id": "t2", "role": "START"}, {"span_id": "c1"}],
        },
    ]
    return Annotation.model_validate(
        {"doc_id": notice.doc_id, "annotator_id": "synthetic", "spans": spans, "events": events}
    )


def whole(notice) -> Window:
    return build_windows(notice, words, 1000)[0]


def resolve(output, notice, windows=None, stats=None):
    stats = stats if stats is not None else ParseStats()
    windows = windows or [whole(notice)]
    events = [e for w in windows for e in parse(output, notice, w, stats)]
    return gold_keys(resolve_document(notice, windows, events, stats)), stats


def test_source_holds_reference_date_and_sentence_codes():
    notice = make_notice(reference_date=datetime.date(2026, 11, 2))
    source = build_source(notice, Window(1, 3))
    assert source.splitlines() == [
        "ngày tham chiếu: 2026-11-02",
        f"@S1 {SENTENCES[1]}",
        f"@S2 {SENTENCES[2]}",
    ]
    assert build_source(make_notice(), Window(0, 1)).startswith("ngày tham chiếu: không rõ\n")


def test_round_trip_writes_one_line_per_event_and_restores_offsets():
    notice = make_notice()
    annotation = make_annotation(notice)
    target = linearize(annotation, notice, whole(notice)).text
    assert target.splitlines() == [
        "ACTION:đăng ký học phần@S1|AUDIENCE:Sinh viên K24@S1|TIME[DEADLINE]:20/11@S1",
        "ACTION:nộp học phí@S2|AUDIENCE:Sinh viên K24@S2|TIME[START]:20/11@S2"
        "|CHANNEL:email phòng đào tạo@S3",
    ]
    prediction, stats = resolve(target + " </s>", notice)
    gold = gold_keys(annotation)
    assert prediction.spans == gold.spans and prediction.links == gold.links
    assert stats.fields == 7 and stats.accepted_events == 2
    assert stats.as_dict()["unsupported_content_rate"] == 0.0


def test_decoded_spacing_after_format_tokens_still_parses():
    notice = make_notice()
    target = linearize(make_annotation(notice), notice, whole(notice)).text
    decoded = target.replace("@", "@ ").replace("|", "| ").replace("\n", "\n ")
    prediction, _ = resolve(decoded, notice)
    assert prediction == gold_keys(make_annotation(notice))


def test_unsupported_and_ambiguous_quotes_are_rejected_and_counted():
    notice = make_notice(("Sinh viên nộp đơn và nộp đơn bổ sung trước 20/11.",))
    output = "ACTION:nộp đơn@S1|TIME[DEADLINE]:20/11@S1\nACTION:nộp đơn bổ sung@S1|CHANNEL:cổng@S1"
    prediction, stats = resolve(output, notice)
    # "nộp đơn" occurs twice; "cổng" is absent. Only the second ACTION survives.
    assert stats.ambiguous_quotes == 1 and stats.unsupported_quotes == 1
    assert stats.events_without_action == 1 and stats.fields == 4
    assert stats.as_dict()["unsupported_content_rate"] == 0.5
    start = notice.text.index("nộp đơn bổ sung")
    assert prediction.spans == {(start, start + 15, "ACTION")} and prediction.links == set()


def test_quote_must_lie_in_the_cited_sentence():
    notice = make_notice()
    _, stats = resolve("ACTION:nộp học phí@S1", notice)
    assert stats.unsupported_quotes == 1 and stats.accepted_events == 0


def test_malformed_fields_are_counted():
    notice = make_notice()
    output = (
        "ACTION:đăng ký học phần@S1|TIME:20/11@S1|AUDIENCE[START]:Sinh viên K24@S1"
        "|CHANNEL:email phòng đào tạo@S9|DOCUMENT:đơn|ACTION:nộp học phí@S2"
    )
    prediction, stats = resolve(output, notice)
    assert stats.malformed_fields == 5
    assert prediction.spans == {(14, 30, "ACTION")}


def test_repeated_quote_in_one_sentence_is_left_out_of_the_target():
    notice = make_notice(("Sinh viên nộp đơn và nộp đơn bổ sung.",))
    spans = [span(notice, "a1", "ACTION", "nộp đơn"), span(notice, "d1", "DOCUMENT", "đơn bổ sung")]
    events = [
        {"event_id": "e1", "action_span_id": "a1", "evidence_sentence_ids": ["s1"], "arguments": []}
    ]
    annotation = Annotation.model_validate(
        {"doc_id": notice.doc_id, "annotator_id": "x", "spans": spans, "events": events}
    )
    target = linearize(annotation, notice, whole(notice))
    assert target.text == EMPTY_TARGET and target.unquotable_spans == 1


def test_find_quote_ignores_whitespace_layout_and_reads_unknown_tokens():
    text = "Email: abc@xyz.vn\n  hạn  nộp… ngày 20/11 ✓."
    assert find_quote(text, "abc@ xyz.vn hạn nộp...") == [(7, text.index("…") + 1)]
    date = text.index("20/11")
    assert find_quote(text, "20/11 <unk>") == [(date, text.index("✓") + 1)]
    assert find_quote(text, "không có") == []


def test_windows_overlap_and_overlap_events_come_from_the_window_farther_from_an_edge():
    notice = make_notice()
    windows = build_windows(notice, words, 26)
    assert [(w.first, w.stop) for w in windows] == [(0, 2), (1, 3)]
    owner = owners(windows)
    assert owner[0] == windows[0] and owner[2] == windows[1]
    # Sentence 1 is an edge of both windows; the tie keeps the earlier window.
    assert owner[1] == windows[0]
    output = "ACTION:nộp học phí@S2|TIME[START]:20/11@S2"
    late = "ACTION:nộp học phí@S1|TIME[START]:20/11@S1"
    stats = ParseStats()
    events = parse(output, notice, windows[0], stats) + parse(late, notice, windows[1], stats)
    annotation = resolve_document(notice, windows, events, stats)
    assert stats.events_outside_owner == 1 and len(annotation.events) == 1


def test_oversized_sentence_forms_its_own_window():
    windows = build_windows(make_notice(), words, 3)
    assert [(w.first, w.stop) for w in windows] == [(0, 1), (1, 2), (2, 3)]


def test_duplicate_events_merge_and_conflicting_roles_keep_the_first():
    notice = make_notice()
    output = (
        "ACTION:đăng ký học phần@S1|TIME[DEADLINE]:20/11@S1\n"
        "ACTION:đăng ký học phần@S1|TIME[START]:20/11@S1|AUDIENCE:Sinh viên K24@S1"
    )
    prediction, stats = resolve(output, notice)
    assert stats.merged_duplicate_events == 1 and stats.conflicting_arguments == 1
    roles = {link[2] for link in prediction.links}
    assert roles == {"DEADLINE", "AUDIENCE"}


def test_event_failing_validation_is_dropped_and_counted():
    notice = make_notice()
    bad = ResolvedField("ACTION", None, 0, 4)  # Not a whole quote but valid offsets.
    window = whole(notice)
    good = parse("ACTION:nộp học phí@S2", notice, window, ParseStats())[0]
    # An ACTION reused as another event's argument breaks the proposal contract.
    broken = ResolvedEvent(window, 0, bad, (ResolvedField("ACTION", None, 0, 4),))
    stats = ParseStats()
    annotation = resolve_document(notice, [window], [good, broken], stats)
    assert stats.invalid_events == 1 and len(annotation.events) == 1


def test_empty_output_counts_an_empty_window():
    notice = make_notice()
    prediction, stats = resolve("</s>", notice)
    assert prediction.spans == set() and stats.empty_windows == 1


def test_scorer_row_lists_spans_twice_and_sorted_links():
    notice = make_notice()
    row = scorer_row(notice.doc_id, gold_keys(make_annotation(notice)))
    assert row["spans"] == row["stage_one_spans"] and row["spans"] == sorted(row["spans"])
    assert all(link[0][2] == "ACTION" for link in row["links"])
