"""Train and apply the candidate filters on the same reviewed candidate batches."""

from dataclasses import dataclass
from itertools import chain
from math import ceil
from typing import cast

from lightgbm import LGBMClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold
from smartnotice.labeling.candidate_data import ReviewedNotice
from smartnotice.labeling.candidate_features import CandidateFeatures, candidate_feature_row
from smartnotice.labeling.candidate_generation import LABELS, generate_span_candidates
from smartnotice.labeling.candidate_metrics import evaluate_candidates, select_threshold
from smartnotice.labeling.candidates import build_candidate_targets
from smartnotice.schemas import CandidateTarget, Notice, SpanLabel

# Used when train contains no examples of a label. Structural time/URL patterns
# do not use these phrase limits.
_FALLBACK_UNITS = 12
_DEFAULT_THRESHOLD = 0.5
# Order equally scoring configurations from stronger to weaker regularization.
_GRID = {
    "logistic": [{"C": value} for value in (0.1, 1.0, 10.0)],
    "forest": [
        {"max_depth": depth, "min_samples_leaf": leaf}
        for depth, leaf in ((4, 5), (8, 5), (8, 2), (15, 2))
    ],
    # Few positive candidates: small trees, and leaves smaller than LightGBM's
    # default of 20 so that splits on positives remain possible.
    "lightgbm": [
        {"n_estimators": rounds, "num_leaves": leaves, "min_child_samples": child}
        for rounds in (30, 50, 100, 300)
        for leaves in (7, 15)
        for child in (10, 5)
    ],
}
_FEATURE_MODES = {
    "combined": {},
    "tfidf": {"context": False, "structured": False, "rules": False},
    "without_context": {"context": False},
    "without_rules": {"rules": False},
}


@dataclass
class _Batch:
    rows: list[dict]
    targets: list[CandidateTarget]
    documents: list[dict]
    sizes: list[int]


def _limits(documents):
    lengths = {label: [] for label in LABELS}
    for item in documents:
        unique = {(span.label, span.start, span.end, span.text) for span in item.spans}
        for label, _, _, text in unique:
            lengths[label].append(len(text.split()))
    return {
        cast(SpanLabel, label): max(1, sorted(values)[ceil(0.95 * len(values)) - 1])
        if values
        else _FALLBACK_UNITS
        for label, values in lengths.items()
    }


def _key(target):
    return target.start, target.end, target.proposed_label


def _batch(documents, limits):
    batch = _Batch([], [], [], [])
    for item in documents:
        candidates = generate_span_candidates(item.notice, limits)
        targets = build_candidate_targets(item.notice, candidates, item.annotation, item.review)
        batch.rows.extend(candidate_feature_row(item.notice, candidate) for candidate in candidates)
        batch.targets.extend(targets)
        batch.sizes.append(len(targets))
        batch.documents.append(
            {
                "gold": {(span.start, span.end, span.label) for span in item.spans},
                "emitted": {_key(row) for row in targets},
                "source": item.notice.source_type,
            }
        )
    return batch


def _score(batch, probabilities, threshold):
    start = 0
    documents = []
    for doc, size in zip(batch.documents, batch.sizes, strict=True):
        stop = start + size
        kept = {
            _key(row)
            for row, probability in zip(
                batch.targets[start:stop], probabilities[start:stop], strict=True
            )
            if probability >= threshold
        }
        documents.append({**doc, "kept": kept})
        start = stop
    return evaluate_candidates(documents)


def _model(family, params, seed):
    if family == "logistic":
        return LogisticRegression(max_iter=1000, random_state=seed, **params)
    if family == "lightgbm":
        return LGBMClassifier(
            learning_rate=0.05,
            subsample=0.8,
            subsample_freq=1,
            colsample_bytree=0.8,
            random_state=seed,
            n_jobs=1,
            deterministic=True,
            force_col_wise=True,
            verbose=-1,
            **params,
        )
    return RandomForestClassifier(n_estimators=300, random_state=seed, n_jobs=1, **params)


def _fit(model, matrix, batch):
    if {row.target for row in batch.targets} != {0, 1}:
        raise ValueError("Training requires both positive and negative reviewed candidates")
    model.fit(matrix, [row.target for row in batch.targets])
    return model


def _probabilities(model, matrix):
    return model.predict_proba(matrix)[:, 1].tolist() if matrix is not None else []


def _grouped_batches(documents, folds=3):
    groups = [item.group_id for item in documents]
    folds = min(folds, len(set(groups)))
    if folds < 2:
        return [], "insufficient_groups"
    batches = []
    for train_ids, held_ids in GroupKFold(n_splits=folds).split(documents, groups=groups):
        fold_train = [documents[index] for index in train_ids]
        limits = _limits(fold_train)
        fit = _batch(fold_train, limits)
        held = _batch([documents[index] for index in held_ids], limits)
        if {row.target for row in fit.targets} != {0, 1}:
            return [], "insufficient_fold_training_classes"
        batches.append((fit, held))
    if not any(row.target == 1 for _, held in batches for row in held.targets):
        return [], "no_positive_out_of_fold_targets"
    return batches, "completed"


def _pooled(batches):
    return _Batch(
        [],
        list(chain.from_iterable(held.targets for _, held in batches)),
        list(chain.from_iterable(held.documents for _, held in batches)),
        list(chain.from_iterable(held.sizes for _, held in batches)),
    )


def _tune_mode(batches, mode, settings, seed):
    matrices = []
    for fit, held in batches:
        encoder = CandidateFeatures(**settings).fit(fit.rows)
        matrices.append(
            (encoder.transform(fit.rows), encoder.transform(held.rows) if held.rows else None)
        )
    pooled = _pooled(batches)
    gold = sum(len(doc["gold"]) for doc in pooled.documents)
    families = tuple(_GRID) if mode == "combined" else ("logistic",)
    for family in families:
        trials = []
        best = None
        for params in _GRID[family]:
            fold_scores = [
                _probabilities(_fit(_model(family, params, seed), x_fit, fit), x_held)
                for (fit, _), (x_fit, x_held) in zip(batches, matrices, strict=True)
            ]
            scores = list(chain.from_iterable(fold_scores))
            threshold = select_threshold(scores, pooled.targets, gold)
            kept = hits = 0
            for score, target in zip(scores, pooled.targets, strict=True):
                if score >= threshold:
                    kept += 1
                    hits += target.target == 1
            trial = {
                "parameters": params,
                "threshold": threshold,
                "out_of_fold_f1": 2 * hits / (gold + kept),
            }
            trials.append(trial)
            if best is None or trial["out_of_fold_f1"] > best["out_of_fold_f1"]:
                best = trial
                best_scores = scores
                best_fold_scores = fold_scores
        yield (
            f"{family}_{mode}",
            trials,
            {
                **best,
                "pooled": _score(pooled, best_scores, best["threshold"])["overall"],
                "folds": [
                    _score(held, scores, best["threshold"])["overall"]
                    for (_, held), scores in zip(batches, best_fold_scores, strict=True)
                ],
            },
            best_scores,
        )


def _cv(documents, seed, folds=3, out_of_fold=None):
    """Tune every model family with GroupKFold; optionally collect out-of-fold scores."""
    batches, status = _grouped_batches(documents, folds)
    if not batches:
        return {"status": status}
    selected, trials = {}, {}
    for mode, settings in _FEATURE_MODES.items():
        for name, results, selection, scores in _tune_mode(batches, mode, settings, seed):
            trials[name] = results
            selected[name] = selection
            if out_of_fold is not None:
                out_of_fold[name] = (scores, selection["threshold"])
    if out_of_fold is not None:
        out_of_fold["__batch__"] = _pooled(batches)
    return {"status": status, "folds": len(batches), "trials": trials, "selected": selected}


def train_development_filters(
    train: list[ReviewedNotice],
    validation: list[ReviewedNotice],
    seed: int,
    folds: int = 5,
) -> tuple[dict, dict, list[dict]]:
    """Tune with grouped K-fold on train plus validation, then refit on both.

    Train and validation form one development set. GroupKFold keeps each frozen
    group in a single fold. Each fold learns phrase limits and feature
    vocabularies on its fitting documents only. Model parameters and decision
    thresholds maximize pooled out-of-fold exact typed-span F1. The returned
    metrics and predictions are out-of-fold scores on the development set, so
    they include selection on those same predictions. Test documents are not
    read. Raises ``ValueError`` if ``folds`` is below two, if the groups
    overlap, if fewer than two groups exist, if any fold's fitting documents
    lack either target class, or if no held-out candidate across all folds is
    positive. A single held-out fold may contain only negative candidates.
    """
    if folds < 2:
        raise ValueError("Development cross-validation requires at least two folds")
    if {doc.group_id for doc in train} & {doc.group_id for doc in validation}:
        raise ValueError("Training and validation groups overlap")
    documents = [*train, *validation]
    out_of_fold: dict = {}
    cv = _cv(documents, seed, folds, out_of_fold)
    if cv["status"] != "completed":
        raise ValueError(f"Development cross-validation failed: {cv['status']}")
    pooled = out_of_fold.pop("__batch__")
    metrics, predictions = _measure(pooled, out_of_fold)
    limits = _limits(documents)
    development = _batch(documents, limits)
    artifact = {"max_units": limits, "encoders": {}, "models": {}}
    for mode, settings in _FEATURE_MODES.items():
        encoder = CandidateFeatures(**settings).fit(development.rows)
        artifact["encoders"][mode] = encoder
        matrix = encoder.transform(development.rows)
        families = tuple(_GRID) if mode == "combined" else ("logistic",)
        for family in families:
            name = f"{family}_{mode}"
            selection = cv["selected"][name]
            model = _model(family, selection["parameters"], seed)
            artifact["models"][name] = {
                "encoder": mode,
                "estimator": _fit(model, matrix, development),
                "threshold": selection["threshold"],
            }
    return (
        artifact,
        {
            "group_cv": cv,
            "threshold_source": "development_group_cv",
            "max_units": limits,
            "length_quantile": 0.95,
            "fallback_units": _FALLBACK_UNITS,
            "training_targets": {
                "positive": sum(row.target == 1 for row in development.targets),
                "negative": sum(row.target == 0 for row in development.targets),
            },
            "models": {
                name: {"parameters": spec["estimator"].get_params(), "threshold": spec["threshold"]}
                for name, spec in artifact["models"].items()
            },
            "development_out_of_fold": metrics,
        },
        predictions,
    )


def train_candidate_filters(
    train: list[ReviewedNotice],
    validation: list[ReviewedNotice],
    seed: int,
    *,
    tune_thresholds_on_validation: bool = False,
) -> tuple[dict, dict, list[dict]]:
    """Fit on train and score validation with thresholds from train CV or validation.

    Optional validation tuning maximizes exact typed-span F1 and requires at
    least one positive validation candidate. The validation scores then describe
    threshold selection. Hyperparameters and feature fitting use train only.
    """
    if {doc.group_id for doc in train} & {doc.group_id for doc in validation}:
        raise ValueError("Training and validation groups overlap")
    limits = _limits(train)
    train_batch, val_batch = _batch(train, limits), _batch(validation, limits)
    if {row.target for row in train_batch.targets} != {0, 1}:
        raise ValueError("Training requires both positive and negative reviewed candidates")
    if not validation:
        raise ValueError("Validation requires at least one reviewed document")
    if tune_thresholds_on_validation and not any(row.target == 1 for row in val_batch.targets):
        raise ValueError("Validation threshold tuning requires a positive reviewed candidate")
    validation_gold = sum(len(doc["gold"]) for doc in val_batch.documents)
    cv = _cv(train, seed)
    selections = cv.get("selected", {})
    threshold_source = "train_group_cv" if selections else "fixed_default"
    if tune_thresholds_on_validation:
        threshold_source = "validation"
    artifact = {"max_units": limits, "encoders": {}, "models": {}}
    validation_scores = {}
    for mode, settings in _FEATURE_MODES.items():
        encoder = CandidateFeatures(**settings).fit(train_batch.rows)
        artifact["encoders"][mode] = encoder
        x_train = encoder.transform(train_batch.rows)
        x_val = encoder.transform(val_batch.rows) if val_batch.rows else None
        families = tuple(_GRID) if mode == "combined" else ("logistic",)
        for family in families:
            name = f"{family}_{mode}"
            selection = selections.get(name, {})
            params = selection.get("parameters", _GRID[family][0])
            model = _fit(_model(family, params, seed), x_train, train_batch)
            probabilities = _probabilities(model, x_val)
            threshold = selection.get("threshold", _DEFAULT_THRESHOLD)
            if tune_thresholds_on_validation:
                threshold = select_threshold(probabilities, val_batch.targets, validation_gold)
            validation_scores[name] = (probabilities, threshold)
            artifact["models"][name] = {
                "encoder": mode,
                "estimator": model,
                "threshold": threshold,
            }
    metrics, predictions = _measure(val_batch, validation_scores)
    return (
        artifact,
        {
            "group_cv": cv,
            "threshold_source": threshold_source,
            "max_units": limits,
            "length_quantile": 0.95,
            "fallback_units": _FALLBACK_UNITS,
            "training_targets": {
                "positive": sum(row.target == 1 for row in train_batch.targets),
                "negative": sum(row.target == 0 for row in train_batch.targets),
            },
            "models": {
                name: {"parameters": spec["estimator"].get_params(), "threshold": spec["threshold"]}
                for name, spec in artifact["models"].items()
            },
            "validation": metrics,
        },
        predictions,
    )


def _evaluate(artifact, batch):
    scores = {}
    matrices = {}
    for mode, encoder in artifact["encoders"].items():
        matrices[mode] = encoder.transform(batch.rows) if batch.rows else None
    for name, spec in artifact["models"].items():
        probabilities = _probabilities(spec["estimator"], matrices[spec["encoder"]])
        scores[name] = probabilities, spec["threshold"]
    return _measure(batch, scores)


def _measure(batch, model_scores):
    scores = {"rules": ([1.0] * len(batch.targets), 1.0), **model_scores}
    metrics = {}
    predictions = []
    for name, (probabilities, threshold) in scores.items():
        metrics[name] = {"selected_threshold": _score(batch, probabilities, threshold)}
        if name != "rules":
            metrics[name]["threshold_0.5"] = _score(batch, probabilities, 0.5)
        for row, probability in zip(batch.targets, probabilities, strict=True):
            predictions.append(
                {
                    **row.model_dump(mode="json"),
                    "system": name,
                    "score": probability,
                    "threshold": threshold,
                    "prediction": int(probability >= threshold),
                }
            )
    return metrics, predictions


def evaluate_candidate_filters(
    artifact: dict, documents: list[ReviewedNotice]
) -> tuple[dict, list[dict]]:
    """Evaluate frozen models and thresholds against the supplied reviewed documents."""
    return _evaluate(artifact, _batch(documents, artifact["max_units"]))


def predict_candidate_filters(artifact: dict, notices: list[Notice]) -> list[dict]:
    """Return offset-only predictions of every combined-feature filter without gold."""
    predictions = []
    encoder = artifact["encoders"]["combined"]
    names = [name for name, spec in artifact["models"].items() if spec["encoder"] == "combined"]
    for notice in notices:
        candidates = generate_span_candidates(notice, artifact["max_units"])
        rows = [candidate_feature_row(notice, candidate) for candidate in candidates]
        matrix = encoder.transform(rows) if rows else None
        for name in names:
            spec = artifact["models"][name]
            scores = _probabilities(spec["estimator"], matrix)
            for candidate, score in zip(candidates, scores, strict=True):
                predictions.append(
                    {
                        **candidate.model_dump(mode="json", exclude={"text"}),
                        "system": name,
                        "score": score,
                        "threshold": spec["threshold"],
                        "prediction": int(score >= spec["threshold"]),
                    }
                )
    return predictions
