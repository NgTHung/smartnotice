"""Package a finished training run and score pairs with the packaged model."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal

import lightgbm
from pydantic import Field, ValidationError, field_validator
from smartnotice.modeling.applicability_features import ApplicabilityInput, FeatureBuilder
from smartnotice.modeling.lexicon import load_lexicon
from smartnotice.schemas import Applicability, Record

_LABELS: tuple[Applicability, ...] = ("APPLIES", "NOT_APPLIES", "UNCLEAR")
_FILES = ("model.txt", "tfidf.json", "feature_names.json")


class Manifest(Record):
    """Provenance, threshold, class order, and file hashes of one packaged model."""

    format_version: Literal[1] = 1
    threshold: float = Field(gt=0, le=1)
    class_order: list[Applicability]
    lexicon_sha256: str
    run_id: str
    training_commit: str
    library_versions: dict[str, str]
    files: dict[str, str]

    @field_validator("class_order")
    @classmethod
    def _every_label_once(cls, value: list[Applicability]) -> list[Applicability]:
        if sorted(value) != sorted(_LABELS):
            raise ValueError("class_order must contain every label once")
        return value

    @field_validator("files")
    @classmethod
    def _every_file(cls, value: dict[str, str]) -> dict[str, str]:
        if set(value) != set(_FILES):
            raise ValueError(f"files must list {', '.join(_FILES)}")
        return value


def package_run(run: Path, tau: Path, output: Path) -> Manifest:
    """Copy a finished LightGBM run and its threshold into a new model directory.

    `run` is a run directory written by the applicability training command and
    `tau` the threshold file chosen from out-of-fold predictions. Raise ValueError
    when the run has no final fit, came from uncommitted code, or `output` exists.
    """
    if output.exists():
        raise ValueError(f"{output} already exists")
    record = json.loads((run / "record.json").read_text(encoding="utf-8"))
    if not record.get("final_fit"):
        raise ValueError("The training run has no final fit")
    if record.get("git_dirty") is not False:
        raise ValueError("The training run used uncommitted code")
    names = json.loads((run / "feature_names.json").read_text(encoding="utf-8"))["final"]
    contents = {
        "model.txt": (run / "model.txt").read_bytes(),
        "tfidf.json": (run / "tfidf.json").read_bytes(),
        "feature_names.json": (json.dumps(names, ensure_ascii=False) + "\n").encode("utf-8"),
    }
    manifest = Manifest(
        threshold=json.loads(tau.read_text(encoding="utf-8"))["models"]["lightgbm"]["tau"],
        class_order=record["final_fit"]["model_class_order"],
        lexicon_sha256=record["lexicon_sha256"],
        run_id=record["run_id"],
        training_commit=record["git_commit"],
        library_versions=record["library_versions"],
        files={name: sha256(content).hexdigest() for name, content in contents.items()},
    )
    output.mkdir(parents=True)
    for name, content in contents.items():
        (output / name).write_bytes(content)
    # Written last, so an interrupted copy has no manifest and cannot be loaded.
    (output / "manifest.json").write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return manifest


def _read(directory: Path, name: str) -> bytes:
    try:
        return (directory / name).read_bytes()
    except OSError as exc:
        raise ValueError(f"The model directory has no readable {name}") from exc


class ApplicabilityModel:
    """Score one event/profile pair at a time with a packaged LightGBM model."""

    def __init__(
        self, builder: FeatureBuilder, booster: lightgbm.Booster, manifest: Manifest
    ) -> None:
        self._builder = builder
        self._booster = booster
        self._columns = [manifest.class_order.index(label) for label in _LABELS]
        self.threshold = manifest.threshold

    @classmethod
    def load(cls, directory: Path) -> "ApplicabilityModel":
        """Load a directory written by `package_run`.

        Raise ValueError when a file is missing or changed, the manifest is
        invalid, or this code uses another lexicon or other features.
        """
        try:
            manifest = Manifest.model_validate_json(_read(directory, "manifest.json"))
        except ValidationError as exc:
            raise ValueError("The model directory has an invalid manifest.json") from exc
        lexicon, digest = load_lexicon()
        if digest != manifest.lexicon_sha256:
            raise ValueError("The model was trained with another version of the lexicon")
        contents = {name: _read(directory, name) for name in _FILES}
        for name, content in contents.items():
            if sha256(content).hexdigest() != manifest.files[name]:
                raise ValueError(f"{name} differs from the packaged file")
        names = json.loads(contents["feature_names.json"])
        builder = FeatureBuilder.restore(lexicon, names, json.loads(contents["tfidf.json"]))
        try:
            booster = lightgbm.Booster(model_str=contents["model.txt"].decode("utf-8"))
        except lightgbm.basic.LightGBMError as exc:
            raise ValueError("LightGBM cannot read model.txt") from exc
        if booster.num_feature() != len(names):
            raise ValueError("model.txt and feature_names.json have different feature counts")
        return cls(builder, booster, manifest)

    def score(self, row: dict) -> tuple[float, float, float]:
        """Return APPLIES, NOT_APPLIES, and UNCLEAR probabilities that sum to one.

        `row` must hold the fields of `ApplicabilityInput`; other keys are rejected.
        """
        matrix = self._builder.transform([ApplicabilityInput.model_validate(row)])
        values = self._booster.predict(matrix, num_threads=1)[0]
        total = float(values.sum())
        applies, not_applies, unclear = (float(values[i]) / total for i in self._columns)
        return applies, not_applies, unclear
