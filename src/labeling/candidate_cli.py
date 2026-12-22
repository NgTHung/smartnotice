"""Provide local training, held-out evaluation and inference for span candidates."""

import argparse
import json
import pickle
import platform
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from smartnotice import schemas
from smartnotice.io import write_jsonl
from smartnotice.labeling import (
    candidate_data,
    candidate_generation,
    candidate_metrics,
    candidates,
)
from smartnotice.labeling.candidate_data import HOLDOUTS, CandidateCorpus, file_sha256
from smartnotice.preprocessing import dates, links, text
from smartnotice.preprocessing.split import DEFAULT_SEED

_ARTIFACT_VERSION = 1
_MODULES = (
    candidate_data,
    candidate_generation,
    candidate_metrics,
    candidates,
    dates,
    links,
    schemas,
    text,
)


def _environment():
    import lightgbm
    import scipy
    import sklearn
    from smartnotice.labeling import candidate_experiment, candidate_features

    lock = Path("uv.lock")
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "scikit_learn": sklearn.__version__,
        "lightgbm": lightgbm.__version__,
        "scipy": scipy.__version__,
        "uv_lock_sha256": file_sha256(lock) if lock.is_file() else None,
        "module_hashes": {
            module.__name__: file_sha256(Path(module.__file__))
            for module in (*_MODULES, candidate_experiment, candidate_features)
        },
    }


def _write_report(output, report, predictions):
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    write_jsonl(output / "predictions.jsonl", predictions)


def _read_artifact(path: Path, environment: dict) -> tuple[dict, str]:
    # The caller must supply a local artifact from the trusted training command.
    data = path.read_bytes()
    try:
        artifact = pickle.loads(data)
        _check_artifact_fields(artifact)
    except (
        pickle.UnpicklingError,
        EOFError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        ImportError,
    ):
        raise ValueError(f"Invalid model checkpoint: {path.name}") from None
    if (
        artifact["artifact_version"] != _ARTIFACT_VERSION
        or artifact["generator_version"] != candidate_generation.GENERATOR_VERSION
        or artifact["environment"]["scikit_learn"] != environment["scikit_learn"]
        or artifact["environment"].get("lightgbm") != environment["lightgbm"]
        or artifact["environment"]["module_hashes"] != environment["module_hashes"]
    ):
        raise ValueError(
            "Model artifact requires the same code, scikit-learn and LightGBM versions as training"
        )
    return artifact, sha256(data).hexdigest()


def _check_artifact_fields(artifact: dict) -> None:
    if (
        not isinstance(artifact, dict)
        or not {"artifact_version", "generator_version", "seed", "synthetic"} <= artifact.keys()
    ):
        raise ValueError("Missing checkpoint metadata")
    if type(artifact["seed"]) is not int or type(artifact["synthetic"]) is not bool:
        raise ValueError("Invalid checkpoint run settings")
    if artifact.get("threshold_source") not in (
        "train_group_cv",
        "fixed_default",
        "validation",
        "development_group_cv",
    ):
        raise ValueError("Invalid checkpoint threshold source")
    environment = artifact["environment"]
    if not isinstance(environment["scikit_learn"], str) or not isinstance(
        environment["module_hashes"], dict
    ):
        raise ValueError("Invalid checkpoint environment")
    if not isinstance(artifact["input_hashes"]["assignments"], str) or not isinstance(
        artifact["development_groups"], dict
    ):
        raise ValueError("Invalid checkpoint split provenance")
    limits, encoders, models = (artifact[key] for key in ("max_units", "encoders", "models"))
    if set(limits) != set(candidate_generation.LABELS) or any(
        type(limit) is not int or limit < 1 for limit in limits.values()
    ):
        raise ValueError("Invalid checkpoint phrase limits")
    combined = {"logistic_combined", "forest_combined", "lightgbm_combined"}
    if (
        not all(isinstance(value, dict) for value in (encoders, models))
        or "combined" not in encoders
        or not combined <= models.keys()
        or any(models[name]["encoder"] != "combined" for name in combined)
    ):
        raise ValueError("Missing candidate filters")
    for spec in models.values():
        encoder = encoders[spec["encoder"]]
        if not (
            callable(getattr(encoder, "transform", None))
            and callable(getattr(spec["estimator"], "predict_proba", None))
            and type(spec["threshold"]) in (int, float)
            and 0 <= spec["threshold"] <= 1.01
        ):
            raise ValueError("Invalid model or encoder")


def _train(args):
    from smartnotice.labeling.candidate_experiment import (
        train_candidate_filters,
        train_development_filters,
    )

    start = perf_counter()
    corpus = CandidateCorpus(args.snapshot, args.reviews, synthetic=args.synthetic)
    train, validation = (corpus.load(split) for split in candidate_data.DEVELOPMENT)
    if args.development_folds is not None:
        artifact, results, predictions = train_development_filters(
            train, validation, args.seed, args.development_folds
        )
    else:
        artifact, results, predictions = train_candidate_filters(
            train,
            validation,
            args.seed,
            tune_thresholds_on_validation=args.tune_thresholds_on_validation,
        )
    metadata = {
        "artifact_version": _ARTIFACT_VERSION,
        "generator_version": candidate_generation.GENERATOR_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "seed": args.seed,
        "synthetic": args.synthetic,
        "threshold_source": results["threshold_source"],
        "environment": _environment(),
        "input_hashes": corpus.hashes,
        "split_counts": corpus.summary,
        "split_settings": corpus.split_settings,
        "elapsed_seconds": perf_counter() - start,
    }
    args.output.mkdir(parents=True, exist_ok=False)
    _write_report(args.output, {**metadata, **results, "checkpoint": "models.pkl"}, predictions)
    with (args.output / "models.pkl").open("xb") as file:
        pickle.dump({**artifact, **metadata, "development_groups": corpus.source_groups}, file)


def _evaluate(args):
    from smartnotice.labeling.candidate_experiment import evaluate_candidate_filters

    start = perf_counter()
    environment = _environment()
    artifact, checkpoint_hash = _read_artifact(args.models, environment)
    corpus = CandidateCorpus(args.snapshot, args.reviews, synthetic=artifact["synthetic"])
    if corpus.hashes["assignments"] != artifact["input_hashes"]["assignments"]:
        raise ValueError("Held-out evaluation requires the exact frozen training assignments")
    corpus.source_groups.update(artifact["development_groups"])
    documents = corpus.load(args.split)
    metrics, predictions = evaluate_candidate_filters(artifact, documents)
    args.output.mkdir(parents=True, exist_ok=False)
    _write_report(
        args.output,
        {
            "split": args.split,
            "synthetic": artifact["synthetic"],
            "threshold_source": artifact["threshold_source"],
            "seed": artifact["seed"],
            "generator_version": artifact["generator_version"],
            "checkpoint_sha256": checkpoint_hash,
            "input_hashes": corpus.hashes,
            "split_counts": corpus.summary,
            "environment": environment,
            "elapsed_seconds": perf_counter() - start,
            "metrics": metrics,
        },
        predictions,
    )


def _predict(args):
    from smartnotice.labeling.candidate_experiment import predict_candidate_filters

    start = perf_counter()
    environment = _environment()
    artifact, checkpoint_hash = _read_artifact(args.models, environment)
    notices = list(candidate_data.read_candidate_notices(args.notices).values())
    for notice in notices:
        if notice.synthetic != artifact["synthetic"]:
            raise ValueError(f"Synthetic flag differs from checkpoint mode: {notice.doc_id}")
    predictions = predict_candidate_filters(artifact, notices)
    report = {
        "synthetic": artifact["synthetic"],
        "threshold_source": artifact["threshold_source"],
        "checkpoint_sha256": checkpoint_hash,
        "input_hashes": {"notices": file_sha256(args.notices)},
        "documents": len(notices),
        "prediction_rows": len(predictions),
        "generator_version": artifact["generator_version"],
        "environment": environment,
        "elapsed_seconds": perf_counter() - start,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with args.report.open("x", encoding="utf-8") as file:
            created = True
            file.write(json.dumps(report, indent=2) + "\n")
        write_jsonl(args.output, predictions, exclusive=True)
    except OSError:
        if created:
            args.report.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> None:
    """Run a candidate experiment command or exit with a safe input error."""
    parser = argparse.ArgumentParser(prog="smartnotice-candidates", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    train = sub.add_parser(
        "train",
        help="Tune the span filters with grouped cross-validation on train, "
        "or on train plus validation with --development-folds",
    )
    train.add_argument("--seed", type=int, default=DEFAULT_SEED)
    train.add_argument("--synthetic", action="store_true", help="Require synthetic fixtures")
    thresholds = train.add_mutually_exclusive_group()
    thresholds.add_argument(
        "--tune-thresholds-on-validation",
        action="store_true",
        help="Choose thresholds that maximize validation exact typed-span F1",
    )
    thresholds.add_argument(
        "--development-folds",
        type=int,
        metavar="K",
        help="Tune with grouped K-fold on train plus validation and refit on both",
    )
    evaluate = sub.add_parser("evaluate", help="Evaluate a frozen model on a named held-out split")
    evaluate.add_argument("--split", choices=HOLDOUTS, required=True)
    predict = sub.add_parser(
        "predict", help="Score prepared notices with every combined-feature filter"
    )
    predict.add_argument("--notices", type=Path, required=True)
    for command in (train, evaluate):
        command.add_argument("--snapshot", type=Path, required=True)
        command.add_argument("--reviews", type=Path, required=True)
    for command in (evaluate, predict):
        command.add_argument(
            "--models", type=Path, required=True, help="Trusted local model artifact"
        )
    for command in (train, evaluate, predict):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        outputs = [args.output]
        if args.command == "predict":
            args.report = args.output.with_name(args.output.name + ".report.json")
            outputs.append(args.report)
        for path in outputs:
            if path.exists() or path.is_symlink():
                raise ValueError(f"Output already exists: {path}")
        {"train": _train, "evaluate": _evaluate, "predict": _predict}[args.command](args)
    except ModuleNotFoundError as exc:
        if exc.name not in {"numpy", "scipy", "sklearn", "lightgbm"}:
            raise
        parser.exit(1, "smartnotice-candidates: install the ML extra with uv sync --extra ml\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"smartnotice-candidates: {exc}\n")
