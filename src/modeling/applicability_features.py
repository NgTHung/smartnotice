"""Build model inputs and comparison features for event/profile pairs."""

from collections.abc import Sequence
from typing import Literal

import numpy as np
from pydantic import ValidationError
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from smartnotice.labeling.profiles import DEGREE_LEVELS, STATUSES
from smartnotice.labeling.validation import validate_annotation
from smartnotice.modeling.audience_cues import (
    ApplicabilityInput,
    AudienceCues,
    admission_year_for_study_year,
    cross_features,
    extract_audience_cues,
)
from smartnotice.modeling.lexicon import Lexicon
from smartnotice.schemas import Annotation, Notice

__all__ = [
    "ApplicabilityInput",
    "AudienceCues",
    "FeatureBuilder",
    "admission_year_for_study_year",
    "build_inputs",
    "cross_features",
    "extract_audience_cues",
]

AudienceSource = Literal["human", "predicted", "none"]
_PROFILE_FIELDS = ("cohort", "degree_level", "major", "program", "status")


def _span_texts(annotation: Annotation, notice: Notice) -> dict[str, tuple[list[str], list[str]]]:
    validate_annotation(annotation, notice)
    spans = {span.span_id: span for span in annotation.spans}
    evidence = {}
    for event in annotation.events:
        linked = [spans[arg.span_id] for arg in event.arguments]
        evidence[event.event_id] = (
            [span.text for span in linked if span.label == "AUDIENCE"],
            [span.text for span in linked if span.label == "CONDITION"],
        )
    return evidence


def build_inputs(
    pairs: list[dict],
    notices: list[Notice],
    annotations: list[Annotation] | None,
    source: AudienceSource,
) -> list[ApplicabilityInput]:
    """Allowlist pair data and join event span text by document and event ID.

    Human and predicted modes require annotations aligned to the pair event
    IDs. Their span offsets refer to the prepared notice in Python code points.
    Event-text mode sets both span lists to None. Invalid joins raise ValueError
    with the one-based pair line.
    """
    if source not in {"human", "predicted", "none"}:
        raise ValueError("Audience source must be human, predicted, or none")
    if source != "none" and annotations is None:
        raise ValueError(f"{source} mode requires audience annotations")
    documents = {notice.doc_id: notice for notice in notices}
    if len(documents) != len(notices):
        raise ValueError("Notice document IDs must be unique")
    labels = {annotation.doc_id: annotation for annotation in annotations or []}
    if source != "none" and len(labels) != len(annotations or []):
        raise ValueError("Audience annotation document IDs must be unique")

    evidence: dict[str, dict[str, tuple[list[str], list[str]]]] = {}
    inputs = []
    for line, pair in enumerate(pairs, 1):
        location = f"pair line {line}"
        try:
            doc_id, event_id = pair["doc_id"], pair["event_id"]
            notice = documents[doc_id]
            if source == "none":
                audience, conditions = None, None
            else:
                if doc_id not in evidence:
                    evidence[doc_id] = _span_texts(labels[doc_id], notice)
                audience, conditions = evidence[doc_id][event_id]
            profile = pair["profile"]
            if not isinstance(profile, dict):
                raise ValueError("profile must be an object")
            item = ApplicabilityInput(
                doc_id=doc_id,
                event_id=event_id,
                profile_id=pair["profile_id"],
                event_text=pair["event_text"],
                audience_texts=audience,
                condition_texts=conditions,
                reference_date=notice.reference_date,
                source_type=notice.source_type,
                **{field: profile.get(field) for field in _PROFILE_FIELDS},
            )
        except KeyError as exc:
            raise ValueError(f"{location}: missing field or unknown reference {exc}") from None
        except ValidationError as exc:
            fields = ", ".join(
                ".".join(map(str, error["loc"])) for error in exc.errors(include_input=False)
            )
            raise ValueError(f"{location}: invalid applicability input fields: {fields}") from None
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{location}: {exc}") from None
        inputs.append(item)
    return inputs


def _cue_features(cues: AudienceCues) -> dict[str, float]:
    counts = {
        "cohort": len(cues.cohorts)
        + int(cues.cohort_min is not None)
        + int(cues.cohort_max is not None),
        "degree_level": len(cues.degrees),
        "major": len(cues.majors),
        "program": len(cues.programs),
        "status": len(cues.statuses),
        "excluded_status": len(cues.excluded_statuses),
    }
    features = {f"cue_{name}_count": float(count) for name, count in counts.items()}
    features.update({f"cue_{name}_present": float(count > 0) for name, count in counts.items()})
    features.update(
        cohort_min_present=float(cues.cohort_min is not None),
        cohort_max_present=float(cues.cohort_max is not None),
        cohort_unresolved=float(cues.cohort_unresolved),
        all_students=float(cues.all_students),
        outside_population=float(cues.outside_population),
        unrepresented=float(cues.unrepresented),
        condition=float(cues.condition),
        absent=float(cues.absent),
        n_audience=float(cues.n_audience),
        n_condition=float(cues.n_condition),
        audience_chars=float(cues.audience_chars),
    )
    return features


def _distinct_events(items: Sequence[ApplicabilityInput]) -> dict[tuple[str, str], str]:
    texts: dict[tuple[str, str], str] = {}
    for item in items:
        key = (item.doc_id, item.event_id)
        if texts.setdefault(key, item.event_text) != item.event_text:
            raise ValueError(f"Inconsistent event text for document/event {key}")
    return texts


class FeatureBuilder:
    """Build sparse cue, profile, comparison, and optional TF-IDF features."""

    def __init__(
        self, lexicon: Lexicon, *, tfidf: bool = True, source_feature: bool = True
    ) -> None:
        self._lexicon = lexicon
        self._tfidf = tfidf
        self._source_feature = source_feature
        self._vectorizer: TfidfVectorizer | None = None
        self.feature_names: list[str] = []
        self._structured_size = 0

    def _pair_features(self, item: ApplicabilityInput, cues: AudienceCues) -> dict[str, float]:
        features = cross_features(cues, item)
        features.update(
            {
                f"profile_degree_{value}": float(item.degree_level == value)
                for value in DEGREE_LEVELS
            }
        )
        features.update(
            {f"profile_status_{value}": float(item.status == value) for value in STATUSES}
        )
        if self._source_feature:
            features.update(
                {f"source_type_{src}": float(item.source_type == src) for src in ("email", "web")}
            )
        return features

    def _structured_names(self, item: ApplicabilityInput) -> list[str]:
        cues = AudienceCues()
        return list(_cue_features(cues)) + list(self._pair_features(item, cues))

    @classmethod
    def restore(
        cls, lexicon: Lexicon, feature_names: list[str], tfidf: dict | None
    ) -> "FeatureBuilder":
        """Rebuild a fitted builder from its feature names and `tfidf_state()`.

        Raise ValueError when the names differ from the ones this code produces,
        because the model would then read values from the wrong columns.
        """
        builder = cls(
            lexicon, tfidf=tfidf is not None, source_feature="source_type_email" in feature_names
        )
        blank = ApplicabilityInput(
            doc_id="",
            event_id="",
            profile_id="",
            event_text="",
            audience_texts=[],
            condition_texts=[],
            reference_date=None,
            source_type="web",
        )
        names = builder._structured_names(blank)
        builder._structured_size = len(names)
        vocabulary = tfidf["vocabulary"] if tfidf else {}
        names += [f"tfidf:{term}" for term in sorted(vocabulary, key=vocabulary.get)]
        if names != feature_names or len(vocabulary) != len(tfidf["idf"] if tfidf else []):
            raise ValueError("The stored feature names do not match this version of the code")
        if vocabulary:
            builder._vectorizer = TfidfVectorizer(
                ngram_range=(1, 2), dtype=np.float32, vocabulary=vocabulary
            )
            builder._vectorizer.idf_ = np.asarray(tfidf["idf"], dtype=np.float32)
        builder.feature_names = names
        return builder

    def fit(self, items: Sequence[ApplicabilityInput]) -> "FeatureBuilder":
        """Fit the word vocabulary on distinct training events and return self.

        Raise ValueError for an empty training set or inconsistent event texts.
        When no term reaches the minimum frequency the TF-IDF block has width zero.
        """
        if not items:
            raise ValueError("Feature fitting requires training pairs")
        texts = list(_distinct_events(items).values())
        self._vectorizer = None
        self.feature_names = self._structured_names(items[0])
        self._structured_size = len(self.feature_names)
        if self._tfidf and len(texts) >= 2:
            vectorizer = TfidfVectorizer(
                ngram_range=(1, 2), min_df=2, max_features=1000, dtype=np.float32
            )
            try:
                vectorizer.fit(texts)
            except ValueError as exc:
                if not str(exc).startswith(("empty vocabulary", "After pruning, no terms remain")):
                    raise
            else:
                self._vectorizer = vectorizer
                self.feature_names.extend(
                    f"tfidf:{term}" for term in vectorizer.get_feature_names_out()
                )
        return self

    def transform(self, items: Sequence[ApplicabilityInput]) -> sparse.csr_matrix:
        """Return one CSR row per item in fitted feature order."""
        if not self.feature_names:
            raise ValueError("Fit the feature builder before transforming pairs")
        if not items:
            return sparse.csr_matrix((0, len(self.feature_names)), dtype=np.float32)
        texts = _distinct_events(items)
        structured = np.empty((len(items), self._structured_size), dtype=np.float32)
        cached = {}
        for row, item in enumerate(items):
            key = (item.doc_id, item.event_id)
            if key not in cached:
                cues = extract_audience_cues(item, self._lexicon)
                cached[key] = (cues, tuple(_cue_features(cues).values()))
            cues, event_features = cached[key]
            structured[row] = (*event_features, *self._pair_features(item, cues).values())
        matrix = sparse.csr_matrix(structured)
        if self._vectorizer is None:
            return matrix
        event_rows = {key: row for row, key in enumerate(texts)}
        tfidf = self._vectorizer.transform(texts.values())
        pair_rows = [event_rows[item.doc_id, item.event_id] for item in items]
        return sparse.hstack((matrix, tfidf[pair_rows]), format="csr")

    def tfidf_state(self) -> dict | None:
        """Return JSON-safe vocabulary and IDF weights, or None when disabled."""
        if not self._tfidf:
            return None
        if not self.feature_names:
            raise ValueError("Fit the feature builder before exporting TF-IDF")
        if self._vectorizer is None:
            return {"vocabulary": {}, "idf": []}
        return {
            "vocabulary": {
                term: int(index) for term, index in self._vectorizer.vocabulary_.items()
            },
            "idf": self._vectorizer.idf_.tolist(),
        }
