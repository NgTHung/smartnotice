"""Build ViT5 window examples and score window predictions without importing torch.

The tokenizer is passed in by the caller. Every function here works with any object that
offers the Hugging Face ``__call__`` and ``decode`` methods, so tests can use a small
stand-in tokenizer.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from smartnotice.modeling.vit5_data import Document
from smartnotice.modeling.vit5_format import (
    EVENT_SEPARATOR,
    FIELD_SEPARATOR,
    SENTENCE_MARK,
    LinkKey,
    ParseStats,
    Prediction,
    ResolvedEvent,
    SpanKey,
    Window,
    build_source,
    build_windows,
    gold_keys,
    linearize,
    parse,
    resolve_document,
)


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


# The ViT5 vocabulary lacks the format characters. Newly added tokens start untrained and
# barely moved in fine-tuning (validation link F1 stayed 0 on 2026-12-08), so the model
# writes them with sentinel tokens that pretraining already taught it to generate.
SENTINELS = {
    SENTENCE_MARK: "<extra_id_0>",
    FIELD_SEPARATOR: "<extra_id_1>",
    EVENT_SEPARATOR: "<extra_id_2>",
}


def to_model_text(text: str) -> str:
    """Replace the format characters of report-format text with their sentinel tokens.

    Raises ``ValueError`` when the text already holds a sentinel token, which would
    decode to a format character the text never had.
    """
    if any(sentinel in text for sentinel in SENTINELS.values()):
        raise ValueError("Text already contains a ViT5 sentinel token")
    for character, sentinel in SENTINELS.items():
        text = text.replace(character, sentinel)
    return text


def from_model_text(text: str) -> str:
    """Turn decoded sentinel tokens back into the report's format characters."""
    for character, sentinel in SENTINELS.items():
        text = text.replace(sentinel, character)
    return text


class SentinelTokenizer:
    """Wrap a tokenizer so that report-format text uses sentinel tokens inside the model.

    Callers keep passing and receiving the report format; encoding maps ``@``, ``|``
    and newlines to sentinels and decoding maps them back. Other attributes, such as
    ``eos_token_id`` and ``save_pretrained``, come from the wrapped tokenizer.
    """

    def __init__(self, tokenizer) -> None:
        self.tokenizer = tokenizer

    def __getattr__(self, name: str):
        return getattr(self.tokenizer, name)

    def __len__(self) -> int:
        return len(self.tokenizer)

    def __call__(self, text: str | list[str], *args, **kwargs):
        """Tokenize one text or a list of texts after mapping format characters."""
        if isinstance(text, str):
            return self.tokenizer(to_model_text(text), *args, **kwargs)
        return self.tokenizer([to_model_text(item) for item in text], *args, **kwargs)

    def decode(self, ids, **kwargs) -> str:
        """Decode ids and map sentinel tokens back to format characters."""
        return from_model_text(self.tokenizer.decode(ids, **kwargs))


def token_counter(tokenizer) -> Callable[[str], int]:
    """Return a function counting the tokens of text without special tokens."""

    def count(text: str) -> int:
        return len(tokenizer(text, add_special_tokens=False)["input_ids"])

    return count


def decode_ids(tokenizer, ids: Iterable[int]) -> str:
    """Decode ids while keeping the ``<unk>`` tokens that the parser reads."""
    return tokenizer.decode(
        list(ids), skip_special_tokens=False, clean_up_tokenization_spaces=False
    )


def surface_form(tokenizer) -> Callable[[str], str]:
    """Return the form a quote takes after a tokenizer encode/decode round trip."""

    def surface(quote: str) -> str:
        return decode_ids(tokenizer, tokenizer(quote, add_special_tokens=False)["input_ids"])

    return surface


def build_examples(
    documents: Iterable[Document], tokenizer, max_source: int, overlap: int = 1
) -> tuple[list[Example], ExampleStats]:
    """Split documents into sentence windows and serialize their targets.

    A window's source, plus the end-of-sequence token, fits ``max_source`` tokens unless
    one sentence alone is longer; the caller's tokenizer truncation then shortens it.
    Documents without an annotation (test and domain test) get ``target=None``. Raises
    ``ValueError`` when ``max_source`` leaves no room for text.
    """
    if max_source < 2:
        raise ValueError("max_source leaves no room for window text")
    count = token_counter(tokenizer)
    surface = surface_form(tokenizer)
    stats = ExampleStats()
    examples = []
    for document in documents:
        notice = document.notice
        stats.documents += 1
        for window in build_windows(notice, count, max_source - 1, overlap):
            target = None
            if document.annotation is not None:
                built = linearize(document.annotation, notice, window, surface)
                stats.unquotable_spans += built.unquotable_spans
                target = built.text
            examples.append(Example(notice.doc_id, window, build_source(notice, window), target))
            stats.windows += 1
    return examples, stats


def resolve_outputs(
    documents: Iterable[Document], examples: list[Example], outputs: list[str]
) -> tuple[dict[str, Prediction], ParseStats]:
    """Parse generated window outputs and combine them per document.

    ``outputs`` follows the order of ``examples``. Every document receives a
    prediction, empty when none of its windows produced an accepted event. Raises
    ``ValueError`` when the counts differ or an example names an unknown document.
    """
    if len(examples) != len(outputs):
        raise ValueError("Each example needs exactly one generated output")
    notices = {document.notice.doc_id: document.notice for document in documents}
    stats = ParseStats()
    windows: dict[str, list[Window]] = {doc_id: [] for doc_id in notices}
    events: dict[str, list[ResolvedEvent]] = {doc_id: [] for doc_id in notices}
    for example, output in zip(examples, outputs, strict=True):
        if example.doc_id not in notices:
            raise ValueError(f"Example for unknown document: {example.doc_id}")
        notice = notices[example.doc_id]
        windows[example.doc_id].append(example.window)
        events[example.doc_id] += parse(output, notice, example.window, stats)
    predictions = {}
    for doc_id, notice in notices.items():
        annotation = resolve_document(notice, windows[doc_id], events[doc_id], stats)
        predictions[doc_id] = gold_keys(annotation)
    return predictions, stats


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
    """Score typed spans and role-labeled links against the documents' annotations.

    ``link`` is the role-labeled link micro-F1 (the report's main extraction metric) and
    matches the shared extraction scorer, which also drops pairs with several roles. It
    selects checkpoints on validation; reported results come from the shared scorer.
    Raises ``ValueError`` for an unlabeled document.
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
