import pytest
from smartnotice.modeling.vit5_format import (
    EMPTY_TARGET,
    EVENT_MARK,
    FIELD_MARK,
    HEADER_SEPARATOR,
    OCCURRENCE_MARK,
    SPAN_MARK,
    UNKNOWN,
    ParseStats,
    Window,
    build_windows,
    find_quote,
    gold_keys,
    linearize,
    merge,
    parse,
    scorer_row,
    window_text,
)
from smartnotice.schemas import Annotation, Notice

# Synthetic notice: both events share wording, so quotes repeat inside one window.
SENTENCES = (
    "Sinh viên K24 đăng ký học phần trước 20/11.",
    "Sinh viên K24 nộp học phí trước 20/11.",
    "Liên hệ qua email phòng đào tạo.",
)
E, F, S, N = EVENT_MARK, FIELD_MARK, SPAN_MARK, OCCURRENCE_MARK


def words(text: str) -> int:
    return len(text.split())


def make_notice(sentences=SENTENCES, separator="\n") -> Notice:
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
            "reference_date_origin": "missing",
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


def test_round_trip_marks_repeated_quotes_and_restores_offsets():
    notice = make_notice()
    annotation = make_annotation(notice)
    target = linearize(annotation, notice, whole(notice)).text
    assert target.count(E) == 2 and target.count(F) == 5 and S not in target
    assert f"hạn: 20/11 {N} 1" in target and f"bắt đầu: 20/11 {N} 2" in target
    stats = ParseStats()
    prediction = parse(target + " </s>", notice, whole(notice), stats)
    gold = gold_keys(annotation)
    assert prediction.spans == gold.spans
    assert prediction.links == gold.links
    assert stats.accepted_fields == stats.fields == 7
    assert stats.unresolved_quotes == stats.invalid_fields == stats.ambiguous_quotes == 0


def test_linearize_is_deterministic_and_empty_window_is_empty():
    notice = make_notice()
    annotation = make_annotation(notice)
    first = linearize(annotation, notice, whole(notice)).text
    assert first == linearize(annotation, notice, whole(notice)).text
    empty = Annotation(doc_id=notice.doc_id, annotator_id="synthetic", spans=[], events=[])
    assert linearize(empty, notice, whole(notice)).text == EMPTY_TARGET
    stats = ParseStats()
    assert parse("</s>", notice, whole(notice), stats).spans == set()
    assert stats.empty_windows == 1


def test_windows_overlap_and_keep_oversized_sentence_alone():
    notice = make_notice()
    windows = build_windows(notice, words, 17, overlap=1)
    assert [(w.first, w.stop) for w in windows] == [(0, 2), (1, 3)]
    single = build_windows(notice, words, 3, overlap=1)
    assert [(w.first, w.stop) for w in single] == [(0, 1), (1, 2), (2, 3)]
    with pytest.raises(ValueError):
        build_windows(notice, words, 0)


def test_window_split_keeps_unlinked_arguments_as_spans():
    notice = make_notice()
    annotation = make_annotation(notice)
    windows = build_windows(notice, words, 3, overlap=0)
    stats = ParseStats()
    merged = merge(parse(linearize(annotation, notice, w).text, notice, w, stats) for w in windows)
    gold = gold_keys(annotation)
    assert merged.spans == gold.spans
    channel_link = next(link for link in gold.links if link[1][2] == "CHANNEL")
    assert merged.links == gold.links - {channel_link}
    assert linearize(annotation, notice, windows[2]).text == f"{S} kênh: email phòng đào tạo"


def test_quotes_match_across_collapsed_whitespace():
    notice = make_notice(("Sinh viên K24 đăng ký học\nphần trước 20/11.",))
    start = notice.text.index("học\nphần")
    assert find_quote(notice.text, "học phần") == [(start, start + 8)]
    stats = ParseStats()
    output = f"{E} việc: đăng ký học phần {F} hạn: 20/11"
    prediction = parse(output, notice, whole(notice), stats)
    action = next(s for s in prediction.spans if s[2] == "ACTION")
    assert notice.text[action[0] : action[1]] == "đăng ký học\nphần"
    assert len(prediction.links) == 1


def test_unknown_token_matches_unrepresentable_characters():
    notice = make_notice(("Đăng ký từ 20/11–25/11 tại “cổng” trường.",))
    assert find_quote(notice.text, f"20/11{UNKNOWN}25/11") == [(11, 22)]
    assert find_quote(notice.text, f"{UNKNOWN}cổng{UNKNOWN}") == [(27, 33)]
    annotation = Annotation.model_validate(
        {
            "doc_id": notice.doc_id,
            "annotator_id": "synthetic",
            "spans": [
                span(notice, "a1", "ACTION", "Đăng ký"),
                span(notice, "t1", "TIME", "20/11–25/11"),
            ],
            "events": [
                {
                    "event_id": "e1",
                    "action_span_id": "a1",
                    "evidence_sentence_ids": ["s1"],
                    "arguments": [{"span_id": "t1", "role": "EVENT_TIME"}],
                }
            ],
        }
    )
    target = linearize(annotation, notice, whole(notice), lambda q: q.replace("–", UNKNOWN)).text
    assert f"thời gian: 20/11{UNKNOWN}25/11" in target
    prediction = parse(target, notice, whole(notice), ParseStats())
    assert prediction.links == gold_keys(annotation).links


def test_repeated_quote_without_occurrence_resolves_near_action():
    notice = make_notice()
    stats = ParseStats()
    prediction = parse(f"{E} việc: nộp học phí {F} bắt đầu: 20/11", notice, whole(notice), stats)
    ((action, argument, role),) = prediction.links
    assert role == "START" and argument[0] == notice.text.rindex("20/11")
    assert stats.ambiguous_quotes == 1


@pytest.mark.parametrize(
    ("output", "counter"),
    [
        (f"{E} việc: nộp học bổng", "unresolved_quotes"),
        (f"{E} việc: nộp học phí {F} khi nào: 20/11 {N} 2", "invalid_fields"),
        (f"{E} việc: nộp học phí {F} hạn: 20/11 {N} 7", "unresolved_quotes"),
        (f"{E} việc: nộp học phí {F} hạn: 20/11 {N} hai", "invalid_fields"),
        (f"{E} việc: nộp học phí {F} không có dấu hai chấm", "invalid_fields"),
        (f"{E} hạn: 20/11 {N} 1", "events_without_action"),
        (f"{S} hạn: 20/11 {N} 1", "invalid_fields"),
        ("việc: nộp học phí", "malformed_segments"),
        (f"{E} việc: 20/11. Sinh viên", "cross_sentence_spans"),
    ],
)
def test_malformed_fields_are_counted_and_dropped(output, counter):
    notice = make_notice()
    stats = ParseStats()
    prediction = parse(output, notice, whole(notice), stats)
    assert getattr(stats, counter) >= 1
    for start, end, label in prediction.spans:
        assert any(s.start <= start and end <= s.end for s in notice.sentences)
        assert label in {"ACTION", "TIME"}


def test_event_without_action_keeps_arguments_unlinked():
    notice = make_notice()
    stats = ParseStats()
    prediction = parse(f"{E} hạn: 20/11 {N} 1", notice, whole(notice), stats)
    assert prediction.links == set() and len(prediction.spans) == 1


def test_scorer_row_uses_identical_stage_one_spans():
    notice = make_notice()
    annotation = make_annotation(notice)
    row = scorer_row(notice.doc_id, gold_keys(annotation))
    assert row["spans"] == row["stage_one_spans"] and len(row["links"]) == 5
    assert all(len(link) == 3 and link[0][2] == "ACTION" for link in row["links"])


def test_unquotable_action_is_omitted_and_its_arguments_kept_as_spans():
    notice = make_notice()
    annotation = make_annotation(notice)
    target = linearize(
        annotation, notice, whole(notice), lambda q: "không có" if q == "nộp học phí" else q
    )
    assert target.unquotable_spans == 1 and target.text.count(E) == 1
    prediction = parse(target.text, notice, whole(notice), ParseStats())
    gold = gold_keys(annotation)
    assert prediction.spans == {s for s in gold.spans if s[2] != "ACTION" or s[0] < 20}
    assert all(link[0][0] < 20 for link in prediction.links)


def test_unknown_token_edges_do_not_absorb_whitespace():
    text = "Mở “cổng” và đọc trường… xem 20/11 – 25/11."
    start = text.index("“")
    assert find_quote(text, f"{UNKNOWN}cổng{UNKNOWN}") == [(start, start + 6)]
    assert find_quote(text, f"20/11{UNKNOWN} 25/11") == [(text.index("20/11"), len(text) - 1)]
    assert find_quote(text, "trường...") == [(text.index("trường"), text.index("…") + 1)]


def header_windows(notice):
    # s1 has 9 words: it fits the header cap and later windows carry it.
    return build_windows(notice, words, 10, overlap=0, header_tokens=9)


def test_header_precedes_later_windows_and_maps_offsets_back():
    notice = make_notice()
    windows = header_windows(notice)
    assert [(w.first, w.stop, w.header_stop) for w in windows] == [(0, 1, 0), (1, 2, 1), (2, 3, 1)]
    second = windows[1]
    text = window_text(notice, second)
    assert text == SENTENCES[0] + HEADER_SEPARATOR + SENTENCES[1]
    start = text.index("nộp học phí")
    assert second.to_document(start, start + 11) == (
        notice.text.index("nộp học phí"),
        notice.text.index("nộp học phí") + 11,
    )
    assert second.to_document(0, 4) == (0, 4)
    junction = len(SENTENCES[0]) - 2
    assert second.to_document(junction, junction + 5) is None
    assert second.to_window(0, 4) == (0, 4) and second.in_header(0, 4)
    assert not second.in_header(*second.to_document(start, start + 11))
    assert build_windows(notice, words, 10, overlap=0) == [
        Window(w.first, w.stop, w.start, w.end) for w in windows
    ]


def test_header_argument_links_to_action_in_later_window():
    notice = make_notice()
    spans = [
        span(notice, "u1", "AUDIENCE", "Sinh viên K24"),
        span(notice, "a1", "ACTION", "đăng ký học phần"),
        span(notice, "a2", "ACTION", "nộp học phí"),
    ]
    events = [
        {"event_id": "e1", "action_span_id": "a1", "evidence_sentence_ids": ["s1"],
         "arguments": [{"span_id": "u1"}]},
        {"event_id": "e2", "action_span_id": "a2", "evidence_sentence_ids": ["s1", "s2"],
         "arguments": [{"span_id": "u1"}]},
    ]  # fmt: skip
    annotation = Annotation.model_validate(
        {"doc_id": notice.doc_id, "annotator_id": "synthetic", "spans": spans, "events": events}
    )
    windows = header_windows(notice)
    second = linearize(annotation, notice, windows[1]).text
    # The header's own event and spans stay with the window whose body holds them.
    assert second == f"{E} việc: nộp học phí {F} đối tượng: Sinh viên K24 {N} 1"
    assert linearize(annotation, notice, windows[2]).text == EMPTY_TARGET
    stats = ParseStats()
    merged = merge(parse(linearize(annotation, notice, w).text, notice, w, stats) for w in windows)
    assert merged.spans == gold_keys(annotation).spans
    assert merged.links == gold_keys(annotation).links
    plain = build_windows(notice, words, 10, overlap=0)
    lost = merge(parse(linearize(annotation, notice, w).text, notice, w, stats) for w in plain)
    assert len(lost.links) == 1


def test_quote_across_header_junction_is_rejected():
    notice = make_notice()
    window = header_windows(notice)[1]
    stats = ParseStats()
    prediction = parse(f"{S} việc: 20/11. Sinh viên", notice, window, stats)
    assert prediction.spans == set() and stats.cross_sentence_spans == 1
