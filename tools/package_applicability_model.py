"""Package an applicability training run and check it against saved predictions.

    uv run --extra ml python tools/package_applicability_model.py package --run DIR \\
        --tau FILE --output DIR
    uv run --extra ml python tools/package_applicability_model.py verify --model DIR \\
        --split-root DIR --heldout DIR --predictions FILE

`verify` compares probabilities only. It reports no quality metric, because the
held-out labels must not guide any later choice.
"""

import argparse
import json
from pathlib import Path

from smartnotice.io import read_jsonl
from smartnotice.labeling.pairs import build_pairs
from smartnotice.modeling.applicability_features import build_inputs
from smartnotice.modeling.applicability_model import ApplicabilityModel, package_run
from smartnotice.schemas import Annotation, Notice, Profile

TOLERANCE = 1e-6
SAVED_SEED = 42
LABELS = ("APPLIES", "NOT_APPLIES", "UNCLEAR")


def _key(row: dict) -> tuple[str, str, str]:
    return row["doc_id"], row["event_id"], row["profile_id"]


def verify(model_dir: Path, split_root: Path, heldout: Path, predictions: Path) -> dict:
    """Return pair counts and the largest probability difference from saved predictions."""
    model = ApplicabilityModel.load(model_dir)
    notices = [
        Notice.model_validate(row)
        for split in ("test", "domain_test")
        for row in read_jsonl(split_root / split / "notices.jsonl")
    ]
    documents = {notice.doc_id for notice in notices}
    reference = split_root / "reference_only_do_not_train_on_test" / "annotations.jsonl"
    annotations = [
        Annotation.model_validate(row)
        for row in read_jsonl(reference)
        if row["doc_id"] in documents
    ]
    profiles = [Profile.model_validate(row) for row in read_jsonl(heldout / "profiles.jsonl")]
    built = {_key(pair): pair for pair in build_pairs(notices, annotations, profiles)}
    saved = {
        _key(row): row["probabilities"]
        for row in read_jsonl(predictions)
        if row["model"] == "lightgbm" and row["seed"] == SAVED_SEED
    }
    keys = [_key(row) for row in read_jsonl(heldout / "sample.jsonl")]
    found = [key for key in keys if key in built and key in saved]
    inputs = build_inputs([built[key] for key in found], notices, annotations, "human")
    largest = 0.0
    for key, item in zip(found, inputs, strict=True):
        for label, value in zip(LABELS, model.score(item.model_dump()), strict=True):
            largest = max(largest, abs(value - saved[key][label]))
    return {
        "pairs": len(found),
        "missing": len(keys) - len(found),
        "max_absolute_difference": largest,
    }


def main() -> int:
    """Run the selected command and return the process exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("package")
    for option in ("--run", "--tau", "--output"):
        package.add_argument(option, type=Path, required=True)
    check = commands.add_parser("verify")
    for option in ("--model", "--split-root", "--heldout", "--predictions"):
        check.add_argument(option, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "package":
        print(package_run(args.run, args.tau, args.output).model_dump_json(indent=2))
        return 0
    result = verify(args.model, args.split_root, args.heldout, args.predictions)
    print(json.dumps(result))
    passed = result["pairs"] and not result["missing"]
    return 0 if passed and result["max_absolute_difference"] <= TOLERANCE else 1


if __name__ == "__main__":
    raise SystemExit(main())
