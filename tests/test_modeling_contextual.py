from datetime import date

import pytest
from smartnotice.modeling.data import Document, labeled_links
from smartnotice.preprocessing.dates import normalize_time_evidence
from smartnotice.schemas import Annotation, Argument, Event, Sentence, Span

pytest.importorskip("torch")
pytest.importorskip("sklearn")
from smartnotice.modeling.contextual import (
    ContextExtractor,
    DocumentTemplateExtractor,
    TemplateExtractor,
)
from smartnotice.modeling.extraction import decode_notice
from smartnotice.modeling.metrics import date_map, date_scores


def test_normalizing_time_evidence_keeps_exact_link_offsets(notices):
    text = "Nộp đơn trước ngày 25/11/2026."
    sentence = Sentence(sentence_id="s1", start=0, end=len(text), text=text)
    notice = notices[0].model_copy(update={"text": text, "sentences": [sentence]})
    action = (0, len("Nộp đơn"), "ACTION")
    full_time = (text.index("trước"), len(text) - 1, "TIME")
    bare_time = (text.index("25/"), len(text) - 1, "TIME")
    scored = decode_notice(
        notice,
        {action, full_time},
        {(action, full_time, "DEADLINE")},
        "fixture",
        time_normalizer=normalize_time_evidence,
    )
    strict = decode_notice(notice, {action, full_time}, {(action, full_time, "DEADLINE")}, "strict")
    reference = decode_notice(
        notice, {action, bare_time}, {(action, bare_time, "DEADLINE")}, "reference"
    )
    assert labeled_links(scored) == labeled_links(strict)
    assert scored.events[0].arguments[0].normalized_date == date(2026, 11, 25)
    assert strict.events[0].arguments[0].normalized_date is None
    assert date_scores(date_map(reference), date_map(scored))["explicit"]["correct_dates"] == 0


def test_context_pipeline_recovers_evidence_from_a_notice_without_annotations(notices):
    sentence = Sentence(sentence_id="s1", start=0, end=13, text="Nộp đơn 20/11")
    notice = notices[0].model_copy(update={"text": sentence.text, "sentences": [sentence]})
    spans = [
        Span(span_id="a", start=0, end=7, text="Nộp đơn", label="ACTION"),
        Span(span_id="t", start=8, end=13, text="20/11", label="TIME"),
    ]
    original = Annotation(
        doc_id=notice.doc_id,
        annotator_id="fixture",
        spans=spans,
        events=[
            Event(
                event_id="e",
                action_span_id="a",
                evidence_sentence_ids=["s1"],
                arguments=[Argument(span_id="t", role="DEADLINE")],
            )
        ],
    )
    model = ContextExtractor(42)
    model.fit([Document(notice, original, "fixture")])
    predicted = model.spans(notice)
    links = {link for link, score in model.links(notice, predicted) if score >= 0.5}
    result = decode_notice(notice, predicted, links, "context-prediction")
    assert labeled_links(result) == labeled_links(original)
    assert all(notice.text[s.start : s.end] == s.text for s in result.spans)
    sentence_model = TemplateExtractor(model, 0.65)
    docs = [Document(notice, original, "fixture")]
    sentence_model.fit(docs)
    doc_model = DocumentTemplateExtractor(sentence_model, 0.60)
    doc_model.fit(docs)
    changed = sentence.model_copy(update={"text": "Nộp đơn 25/12"})
    unseen = notice.model_copy(update={"text": changed.text, "sentences": [changed]})
    predicted, scored = doc_model.candidates(unseen)
    result = decode_notice(unseen, predicted, {k for k, v in scored if v >= 0.65}, "prediction")
    assert labeled_links(result) == labeled_links(original)
    assert "25/12" in {s.text for s in result.spans}
