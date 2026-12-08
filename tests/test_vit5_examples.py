import math
import random

import pytest
from smartnotice.modeling.vit5_data import Document
from smartnotice.modeling.vit5_examples import (
    PREFIX,
    build_examples,
    exact_scores,
    field_confidences,
    resolve_outputs,
    single_role_links,
    window_budget,
)
from smartnotice.modeling.vit5_format import Prediction, filter_by_confidence, gold_keys
from test_vit5_format import make_annotation, make_notice


class WordTokenizer:
    """Whitespace stand-in for the ViT5 tokenizer: one token per word, id 1 is </s>."""

    def __init__(self) -> None:
        self.vocab = {"</s>": 1}

    def __call__(self, text: str, add_special_tokens: bool = True) -> dict:
        ids = [self.vocab.setdefault(word, len(self.vocab) + 1) for word in text.split()]
        return {"input_ids": ids + [1] if add_special_tokens else ids}

    def decode(self, ids, **_) -> str:
        words = {index: word for word, index in self.vocab.items()}
        return " ".join(words[i] for i in ids)


def documents(labeled: bool = True) -> list[Document]:
    notice = make_notice()
    return [Document(notice, "g1", make_annotation(notice) if labeled else None)]


def test_examples_round_trip_to_reference_scores():
    docs = documents()
    examples, stats = build_examples(docs, WordTokenizer(), max_source=12)
    assert stats.windows == len(examples) > 1 and stats.unquotable_spans == 0
    assert all(example.source.startswith(PREFIX) for example in examples)
    predictions, parse_stats = resolve_outputs(docs, examples, [e.target for e in examples])
    assert parse_stats.unresolved_quotes == 0
    scores = exact_scores(docs, predictions)
    assert scores["span"]["f1"] == 1.0
    # Narrow windows separate the second event from its CHANNEL argument.
    assert scores["link"]["precision"] == 1.0 and scores["link"]["recall"] < 1.0


def test_unlabeled_documents_have_no_targets_and_empty_outputs_score_zero():
    examples, _ = build_examples(documents(labeled=False), WordTokenizer(), max_source=200)
    assert [e.target for e in examples] == [None]
    predictions, stats = resolve_outputs(documents(), examples, [""])
    assert stats.empty_windows == 1
    assert exact_scores(documents(), predictions)["span"]["predicted"] == 0


def test_window_budget_rejects_prefix_only_inputs():
    tokenizer = WordTokenizer()
    assert window_budget(tokenizer, 10) == 10 - len(PREFIX.split()) - 1
    try:
        window_budget(tokenizer, 3)
    except ValueError:
        pass
    else:
        raise AssertionError("a prefix-only budget must be rejected")


def test_resolve_outputs_requires_one_output_per_example():
    examples, _ = build_examples(documents(), WordTokenizer(), max_source=200)
    try:
        resolve_outputs(documents(), examples, [])
    except ValueError:
        pass
    else:
        raise AssertionError("missing outputs must be rejected")


def test_pairs_with_several_roles_are_dropped_like_the_scorer():
    gold = gold_keys(make_annotation(make_notice()))
    action, argument, role = sorted(gold.links)[0]
    conflicting = {(action, argument, role), (action, argument, "OTHER")}
    assert single_role_links(conflicting) == set()
    prediction = Prediction(set(gold.spans), set(gold.links) | conflicting)
    scores = exact_scores(documents(), {"synthetic0000000001": prediction})
    assert scores["link"]["matched"] == len(gold.links) - 1


def test_field_confidences_follow_parsed_fields_and_filter_drops_dependent_links():
    tokenizer = WordTokenizer()
    tokenizer.convert_tokens_to_ids = lambda tokens: [
        tokenizer(t, False)["input_ids"][0] for t in tokens
    ]
    docs = documents()
    examples, _ = build_examples(docs, tokenizer, max_source=200)
    target = examples[0].target
    ids = tokenizer(target, add_special_tokens=False)["input_ids"]
    markers = set(tokenizer.convert_tokens_to_ids(["<extra_id_0>", "<extra_id_1>", "<extra_id_2>"]))
    # Fields of the first event are certain; every later field has probability 0.25.
    logprobs, seen = [], 0
    for token in ids:
        seen += token in markers
        logprobs.append(0.0 if seen <= 3 else math.log(0.25))
    values = field_confidences(tokenizer, ids, logprobs)
    assert values[:3] == [1.0, 1.0, 1.0] and set(values[3:]) == {0.25}
    predictions, stats = resolve_outputs(docs, examples, [target], [values])
    assert stats.confidence_mismatches == 0
    prediction = predictions["synthetic0000000001"]
    assert len(prediction.confidence) == len(prediction.spans) + len(prediction.links)
    kept = filter_by_confidence(prediction, span_min=0.5, link_min=0.5)
    assert kept.spans and kept.spans < prediction.spans
    assert all(a in kept.spans and b in kept.spans for a, b, _ in kept.links)


def test_confidence_count_mismatch_is_ignored_and_counted():
    tokenizer = WordTokenizer()
    examples, _ = build_examples(documents(), tokenizer, max_source=200)
    predictions, stats = resolve_outputs(documents(), examples, [examples[0].target], [[0.5]])
    assert stats.confidence_mismatches == 1
    assert predictions["synthetic0000000001"].confidence == {}


def test_repetition_counter_flags_decoding_loops():
    vit5_model = pytest.importorskip("smartnotice.modeling.vit5_model")
    loop = " ".join(["<extra_id_0> việc: nộp học phí"] * 2)
    assert vit5_model.is_repetitive(loop)
    event = "<extra_id_0> việc: {} <extra_id_1> đối tượng: K24"
    shared = f"{event.format('a')} {event.format('b')}"
    assert not vit5_model.is_repetitive(shared)


def test_random_windows_are_seeded_and_only_shrink_the_budget():
    docs = documents()
    tokenizer = WordTokenizer()
    fixed, _ = build_examples(docs, tokenizer, max_source=24)
    assert build_examples(docs, tokenizer, max_source=24, rng=None)[0] == fixed

    def draw(seed: int) -> list:
        examples, _ = build_examples(
            docs, tokenizer, max_source=24, rng=random.Random(seed), random_share=1.0
        )
        return [(e.window.first, e.window.stop) for e in examples]

    assert draw(1) == draw(1)
    assert {tuple(draw(seed)) for seed in range(20)} != {tuple(draw(0))}
    budget = window_budget(tokenizer, 24)
    for seed in range(20):
        for example in build_examples(
            docs, tokenizer, max_source=24, rng=random.Random(seed), random_share=1.0
        )[0]:
            # Every window fits the full budget, so no input is truncated by sampling.
            assert len(example.source.split()) - len(PREFIX.split()) <= budget
    unchanged, _ = build_examples(
        docs, tokenizer, max_source=24, rng=random.Random(0), random_share=0.0
    )
    assert unchanged == fixed
    with pytest.raises(ValueError):
        build_examples(docs, tokenizer, max_source=24, rng=random.Random(0), random_share=2)


def test_header_examples_round_trip_and_keep_header_out_of_first_window():
    docs = documents()
    examples, stats = build_examples(docs, WordTokenizer(), max_source=24, header_tokens=9)
    assert len(examples) == 3
    assert stats.unquotable_spans == 0 and examples[0].window.header_stop == 0
    assert all(e.window.header_stop == 1 for e in examples[1:])
    predictions, parse_stats = resolve_outputs(docs, examples, [e.target for e in examples])
    assert parse_stats.unresolved_quotes == parse_stats.cross_sentence_spans == 0
    assert exact_scores(docs, predictions)["span"]["f1"] == 1.0
