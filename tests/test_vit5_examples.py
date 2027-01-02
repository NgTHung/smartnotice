import pytest
from smartnotice.modeling.vit5_data import Document
from smartnotice.modeling.vit5_examples import (
    SentinelTokenizer,
    build_examples,
    exact_scores,
    resolve_outputs,
    single_role_links,
)
from smartnotice.modeling.vit5_format import Prediction, gold_keys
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
    # Each source holds a date line and two of the three sentences.
    examples, stats = build_examples(docs, WordTokenizer(), max_source=28)
    assert stats.windows == len(examples) == 2 and stats.unquotable_spans == 0
    assert all(example.source.startswith("ngày tham chiếu: ") for example in examples)
    predictions, parse_stats = resolve_outputs(docs, examples, [e.target for e in examples])
    assert parse_stats.unsupported_quotes == parse_stats.ambiguous_quotes == 0
    scores = exact_scores(docs, predictions)
    # The second event's CHANNEL lies outside the window that owns its ACTION.
    assert scores["span"]["precision"] == scores["link"]["precision"] == 1.0
    assert scores["link"]["recall"] < 1.0


def test_whole_window_round_trip_is_exact():
    docs = documents()
    examples, _ = build_examples(docs, WordTokenizer(), max_source=200)
    predictions, _ = resolve_outputs(docs, examples, [e.target for e in examples])
    assert predictions["synthetic0000000001"] == gold_keys(docs[0].annotation)


def test_unlabeled_documents_have_no_targets_and_empty_outputs_score_zero():
    examples, _ = build_examples(documents(labeled=False), WordTokenizer(), max_source=200)
    assert [e.target for e in examples] == [None]
    predictions, stats = resolve_outputs(documents(), examples, [""])
    assert stats.empty_windows == 1
    assert exact_scores(documents(), predictions)["span"]["predicted"] == 0


def test_inputs_need_room_and_outputs_need_one_per_example():
    with pytest.raises(ValueError):
        build_examples(documents(), WordTokenizer(), max_source=1)
    examples, _ = build_examples(documents(), WordTokenizer(), max_source=200)
    with pytest.raises(ValueError):
        resolve_outputs(documents(), examples, [])


def test_pairs_with_several_roles_are_dropped_like_the_scorer():
    gold = gold_keys(make_annotation(make_notice()))
    action, argument, role = sorted(gold.links)[0]
    conflicting = {(action, argument, role), (action, argument, "OTHER")}
    assert single_role_links(conflicting) == set()
    prediction = Prediction(set(gold.spans), set(gold.links) | conflicting)
    scores = exact_scores(documents(), {"synthetic0000000001": prediction})
    assert scores["link"]["matched"] == len(gold.links) - 1


class Recorder:
    """Stand-in tokenizer that records its input and decodes to fixed sentinel text."""

    def __init__(self, decoded: str) -> None:
        self.seen = []
        self.decoded = decoded
        self.eos_token_id = 1

    def __call__(self, text, **_) -> dict:
        self.seen.append(text)
        return {"input_ids": [1]}

    def decode(self, ids, **_) -> str:
        return self.decoded


def test_sentinel_tokenizer_writes_format_characters_as_sentinels():
    inner = Recorder("ACTION:nộp đơn<extra_id_0> S1<extra_id_1>TIME[DEADLINE]:20/11<extra_id_0>S1")
    tokenizer = SentinelTokenizer(inner)
    tokenizer("ngày tham chiếu: không rõ\n@S1 a|b")
    tokenizer(["@S2", "x"])
    assert inner.seen == [
        "ngày tham chiếu: không rõ<extra_id_2><extra_id_0>S1 a<extra_id_1>b",
        ["<extra_id_0>S2", "x"],
    ]
    assert tokenizer.decode([1]) == "ACTION:nộp đơn@ S1|TIME[DEADLINE]:20/11@S1"
    assert tokenizer.eos_token_id == 1
    with pytest.raises(ValueError):
        tokenizer("<extra_id_0>")
