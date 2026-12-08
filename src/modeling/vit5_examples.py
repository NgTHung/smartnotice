"""Build ViT5 window examples and score window predictions without importing torch.

The tokenizer is passed in by the caller. Every function here works with any object that
offers the Hugging Face ``__call__`` and ``decode`` methods, so tests can use a small
stand-in tokenizer.
"""

import math
import random
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from smartnotice.modeling.vit5_data import Document
from smartnotice.modeling.vit5_format import (
    EVENT_MARK,
    FIELD_MARK,
    SPAN_MARK,
    LinkKey,
    ParseStats,
    Prediction,
    SpanKey,
    Window,
    build_windows,
    gold_keys,
    linearize,
    merge,
    parse,
    window_text,
)

PREFIX = "trích xuất sự kiện: "


@dataclass(frozen=True)
class Example:
    """One model input window and, for labeled documents, its target text."""

    doc_id: str
    window: Window
    source: str
    target: str | None


@dataclass
class ExampleStats:
    """Count windows and the reference spans a target could not quote."""

    documents: int = 0
    windows: int = 0
    unquotable_spans: int = 0


def token_counter(tokenizer) -> Callable[[str], int]:
    """Return a function counting the tokens of text without special tokens."""

    def count(text: str) -> int:
        return len(tokenizer(text, add_special_tokens=False)["input_ids"])

    return count


def decode_ids(tokenizer, ids: Iterable[int]) -> str:
    """Decode ids while keeping sentinel and ``<unk>`` tokens that the parser reads."""
    return tokenizer.decode(
        list(ids), skip_special_tokens=False, clean_up_tokenization_spaces=False
    )


def surface_form(tokenizer) -> Callable[[str], str]:
    """Return the form a quote takes after a tokenizer encode/decode round trip."""

    def surface(quote: str) -> str:
        return decode_ids(tokenizer, tokenizer(quote, add_special_tokens=False)["input_ids"])

    return surface


def window_budget(tokenizer, max_source: int, prefix: str = PREFIX) -> int:
    """Return the window text tokens that fit after the prefix and end-of-sequence token.

    Raises ``ValueError`` when the prefix leaves no room for text.
    """
    budget = max_source - token_counter(tokenizer)(prefix) - 1
    if budget < 1:
        raise ValueError("max_source leaves no room for window text")
    return budget


def build_examples(
    documents: Iterable[Document],
    tokenizer,
    max_source: int,
    overlap: int = 1,
    prefix: str = PREFIX,
    header_tokens: int = 0,
    rng: random.Random | None = None,
    random_share: float = 0.5,
) -> tuple[list[Example], ExampleStats]:
    """Split documents into sentence windows and serialize their targets.

    Documents without an annotation (test and domain test) get ``target=None``. Windows
    follow ``build_windows``; a sentence longer than the budget forms its own window and
    the caller's tokenizer truncation shortens it. ``header_tokens`` adds the notice's
    leading sentences to later windows (see ``build_windows``).

    With ``rng`` (training only), each document is windowed with a smaller budget drawn
    uniformly from ``[budget // 2, budget]`` with probability ``random_share``, so that
    the model sees sentences at different window positions across epochs. Prediction
    callers pass no ``rng`` and get the deterministic windows.
    """
    if not 0 <= random_share <= 1:
        raise ValueError("random_share must lie in [0, 1]")
    count = token_counter(tokenizer)
    full = window_budget(tokenizer, max_source, prefix)
    surface = surface_form(tokenizer)
    stats = ExampleStats()
    examples = []
    for document in documents:
        notice = document.notice
        stats.documents += 1
        budget = full
        if rng is not None and rng.random() < random_share:
            budget = rng.randint(max(1, full // 2), full)
        for window in build_windows(notice, count, budget, overlap, header_tokens):
            target = None
            if document.annotation is not None:
                built = linearize(document.annotation, notice, window, surface)
                stats.unquotable_spans += built.unquotable_spans
                target = built.text
            source = prefix + window_text(notice, window)
            examples.append(Example(notice.doc_id, window, source, target))
            stats.windows += 1
    return examples, stats


def field_confidences(tokenizer, ids: list[int], logprobs: list[float]) -> list[float]:
    """Return one confidence per non-empty generated field, in output order.

    Fields are the token runs after an event, field, or span sentinel, matching the
    fields that ``vit5_format.parse`` reads. A field's confidence is the geometric mean
    of its token probabilities, so it lies in (0, 1]. Sentinel tokens are excluded.
    Raises ``ValueError`` when ``ids`` and ``logprobs`` differ in length.
    """
    if len(ids) != len(logprobs):
        raise ValueError("Each generated token needs one log-probability")
    markers = set(tokenizer.convert_tokens_to_ids([EVENT_MARK, FIELD_MARK, SPAN_MARK]))
    runs: list[list[tuple[int, float]]] = []
    current: list[tuple[int, float]] | None = None
    for token, logprob in zip(ids, logprobs, strict=True):
        if token in markers:
            if current:
                runs.append(current)
            current = []
        elif current is not None:
            current.append((token, logprob))
    if current:
        runs.append(current)
    return [
        math.exp(sum(lp for _, lp in run) / len(run))
        for run in runs
        if decode_ids(tokenizer, [token for token, _ in run]).strip()
    ]


def resolve_outputs(
    documents: Iterable[Document],
    examples: list[Example],
    outputs: list[str],
    confidences: list[list[float]] | None = None,
) -> tuple[dict[str, Prediction], ParseStats]:
    """Parse generated window outputs and merge them per document.

    ``outputs`` and the optional per-field ``confidences`` follow the order of
    ``examples``. Every document receives a prediction, empty when none of its windows
    produced accepted evidence. Raises ``ValueError`` when the counts differ or an
    example names an unknown document.
    """
    if len(examples) != len(outputs) or (
        confidences is not None and len(confidences) != len(outputs)
    ):
        raise ValueError("Each example needs exactly one generated output")
    notices = {document.notice.doc_id: document.notice for document in documents}
    stats = ParseStats()
    windows: dict[str, list[Prediction]] = {doc_id: [] for doc_id in notices}
    for index, (example, output) in enumerate(zip(examples, outputs, strict=True)):
        if example.doc_id not in notices:
            raise ValueError(f"Example for unknown document: {example.doc_id}")
        values = confidences[index] if confidences is not None else None
        windows[example.doc_id].append(
            parse(output, notices[example.doc_id], example.window, stats, values)
        )
    return {doc_id: merge(items) for doc_id, items in windows.items()}, stats


def single_role_links(links: Iterable[LinkKey]) -> set[LinkKey]:
    """Drop ACTION-argument pairs predicted with more than one role, as the scorer does."""
    roles: dict[tuple[SpanKey, SpanKey], set[str]] = defaultdict(set)
    for action, argument, role in links:
        roles[action, argument].add(role)
    return {(a, b, next(iter(r))) for (a, b), r in roles.items() if len(r) == 1}


def prf(expected: set, predicted: set) -> dict:
    """Return exact-match micro precision, recall, F1, and counts; empty ratios are 0."""
    matched = len(expected & predicted)
    total = len(expected) + len(predicted)
    return {
        "precision": matched / len(predicted) if predicted else 0.0,
        "recall": matched / len(expected) if expected else 0.0,
        "f1": 2 * matched / total if total else 0.0,
        "matched": matched,
        "predicted": len(predicted),
        "expected": len(expected),
    }


def exact_scores(documents: Iterable[Document], predictions: dict[str, Prediction]) -> dict:
    """Score typed spans and labeled links against the documents' annotations.

    Matches the span and link micro-F1 of the shared extraction scorer, which also drops
    pairs with several roles. It is used for checkpoint selection on validation; reported
    results come from the shared scorer. Raises ``ValueError`` for an unlabeled document.
    """
    spans, gold_spans, links, gold_links = set(), set(), set(), set()
    for document in documents:
        if document.annotation is None:
            raise ValueError(f"Unlabeled document cannot be scored: {document.notice.doc_id}")
        doc_id = document.notice.doc_id
        gold = gold_keys(document.annotation)
        prediction = predictions.get(doc_id, Prediction())
        gold_spans |= {(doc_id, *span) for span in gold.spans}
        spans |= {(doc_id, *span) for span in prediction.spans}
        gold_links |= {(doc_id, *link) for link in gold.links}
        links |= {(doc_id, *link) for link in single_role_links(prediction.links)}
    return {"span": prf(gold_spans, spans), "link": prf(gold_links, links)}
