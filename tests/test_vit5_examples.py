from smartnotice.modeling.vit5_data import Document
from smartnotice.modeling.vit5_examples import (
    PREFIX,
    build_examples,
    exact_scores,
    resolve_outputs,
    single_role_links,
    window_budget,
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
