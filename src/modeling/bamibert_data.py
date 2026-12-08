"""Join frozen applicability labels to the text available to a cross-encoder.

The event and profile templates follow the applicability trainer at fc71355.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import get_args

from smartnotice.labeling.validation import validate_annotation
from smartnotice.schemas import Annotation, Applicability, Notice

_LABELS = get_args(Applicability)
_PROFILE_FIELDS = {
    "cohort": "Khóa tuyển sinh",
    "degree_level": "Bậc học",
    "major": "Ngành",
    "program": "Chương trình",
    "status": "Trạng thái",
}


@dataclass(frozen=True)
class BamiPair:
    """Keep scoring identifiers and label alongside the two model inputs."""

    doc_id: str
    event_id: str
    profile_id: str
    group_id: str
    label: Applicability
    context: str = field(repr=False)
    profile_text: str = field(repr=False)

    def metadata(self) -> dict[str, str]:
        """Return identifiers and the reference label for prediction records."""
        return {
            "doc_id": self.doc_id,
            "event_id": self.event_id,
            "profile_id": self.profile_id,
            "group_id": self.group_id,
            "label": self.label,
        }


def _event_texts(notice: Notice, annotation: Annotation) -> dict[str, tuple[str, str]]:
    validate_annotation(annotation, notice)
    spans = {span.span_id: span for span in annotation.spans}
    sentences = {sentence.sentence_id: sentence for sentence in notice.sentences}
    result = {}
    for event in annotation.events:
        linked = [spans[argument.span_id] for argument in event.arguments]
        evidence = [sentences[identifier] for identifier in event.evidence_sentence_ids]
        context = "\n".join(
            [
                f"Công việc: {spans[event.action_span_id].text}",
                *(f"Đối tượng: {span.text}" for span in linked if span.label == "AUDIENCE"),
                *(f"Điều kiện: {span.text}" for span in linked if span.label == "CONDITION"),
                *(sentence.text for sentence in sorted(evidence, key=lambda item: item.start)),
            ]
        )
        result[event.event_id] = context, "\n".join(sentence.text for sentence in evidence)
    return result


def _profile_text(values: dict) -> str:
    return " | ".join(
        f"{title}: {values[name] if values[name] is not None else 'chưa cung cấp'}"
        for name, title in _PROFILE_FIELDS.items()
    )


def _inventory(pairs: list[BamiPair]) -> dict:
    counts = Counter(pair.label for pair in pairs)
    return {
        "documents": len({pair.doc_id for pair in pairs}),
        "groups": len({pair.group_id for pair in pairs}),
        "events": len({(pair.doc_id, pair.event_id) for pair in pairs}),
        "pairs": len(pairs),
        "labels": {label: counts[label] for label in _LABELS},
    }
