# Applicability Questions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Label each tracker task with the report's LightGBM model and ask the student a question whenever the result is `UNCLEAR`.

**Architecture:** A new `smartnotice.modeling` package holds audience cues, features and a hash-checked model directory. `decisions.py` turns model output into a label, `questions.py` picks the question, and `Timeline` stores the student's answer beside the evidence. The model loads only when `SMARTNOTICE_APPLICABILITY_MODEL` is set; otherwise demo rules decide.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, LightGBM 4.7, scikit-learn 1.9, plain JavaScript dashboard, uv.

**Spec:** [2026-12-25-applicability-questions-design.md](../specs/2026-12-25-applicability-questions-design.md)

## Global Constraints

- Work in `D:/HCMUS/ML/smartnotice-applicability` on branch `feat/applicability-questions`. Do not push. No attribution lines in commits.
- The service uses the threshold from `tau.json`, 0.9608. A firm label needs a winning probability `>=` the threshold.
- Providers are exactly `student`, `mail-recipient`, `lightgbm`, `demo-rules`.
- Importing or running the demo app must not need the `ml` extra. Tests that need it start with `pytest.importorskip("sklearn")`.
- Moved feature code must not change any feature value. Do not edit `applicability_lexicon.json`; its SHA-256 is `85b63ba777478027fc2e2446f57cf69e313864873cb217186c1bee3ba9ef76e9`.
- Never commit the model directory, corpus text or predictions. Held-out data may be used only for the parity check in Task 3, never to select anything.
- Automated tests use invented notices and no network.
- Public functions have type hints and docstrings. Follow `docs/WRITING_GUIDE.md` in prose.
- Before each commit: `uv run --extra ml pytest`, `uv run ruff check .`, `uv run ruff format --check .`.

## Review Focus

1. A profile answer with many tasks: LightGBM confidences shift slightly everywhere, which must not fill the 300-change limit or list "reassessed" entries whose label is the same (Task 5).
2. A workspace saved before this change with `UNCLEAR` tasks and no question: it loads, and the student can still confirm (Tasks 5 and 7).
3. A student types `Công nghệ thông tin` instead of the code `CNTT`: this must match, not conflict (Task 5).
4. A follow-up mail in a thread that earlier named K24 states no audience: the inherited audience applies, so the mail rule must not label it `APPLIES` (Task 5).
5. The model fails while an answer is being applied: the old profile, answer and labels all stay (Task 5).

## Decisions added to the spec

- `GET /v1/profile-options` returns the option lists, so the profile dialog and the questions share one set of labels.
- A profile change records a history entry and a new version only when a task's label or provider changes. Other differences update the task in place, as `acknowledge` does.
- `compose.model.yaml` adds the model mount. The default `compose.yaml` keeps running without a model.

## File map

| File | Responsibility |
|---|---|
| `src/modeling/lexicon.py`, `applicability_lexicon.json` | Versioned vocabulary, shipped as package data |
| `src/modeling/audience_cues.py` | Cues and profile comparisons, no numerical libraries |
| `src/modeling/applicability_features.py` | Pair joining and the sparse feature matrix |
| `src/modeling/applicability_model.py` | Write, check, load and score a model directory |
| `src/app/questions.py` | Question choice, Vietnamese copy, profile code normalization |
| `src/app/decisions.py` | Threshold, mail rule, student's answer, predictor from the environment |
| `tools/package_applicability_model.py` | `package` and `verify` commands |

---

### Task 1: Bring the feature code to this branch

**Files:**
- Create: `src/modeling/__init__.py`, `src/modeling/lexicon.py`, `src/modeling/applicability_lexicon.json`, `src/modeling/audience_cues.py`, `src/modeling/applicability_features.py`
- Create: `tests/applicability_fixture.py`, `tests/test_applicability_features.py`, `tests/test_audience_cues.py`
- Modify: `pyproject.toml` (`packages`, `package-data`), `.dockerignore`, `AGENTS.md` (owner table), `README.md` (layout table)

**Interfaces:**
- Produces, in `audience_cues.py`: `ApplicabilityInput`, `AudienceCues`, `admission_year_for_study_year`, `extract_audience_cues(item: ApplicabilityInput, lexicon: Lexicon) -> AudienceCues`, `cross_features(cues: AudienceCues, item: ApplicabilityInput) -> dict[str, float]`
- Produces, in `applicability_features.py`: `build_inputs(...)`, `FeatureBuilder` with `fit`, `transform`, `tfidf_state`, `feature_names`, and `FeatureBuilder.restore(lexicon: Lexicon, feature_names: list[str], tfidf: dict | None) -> FeatureBuilder`
- Produces, in `lexicon.py`: `load_lexicon(path: Path = DEFAULT_LEXICON_PATH) -> tuple[Lexicon, str]`, `fold_text(value: str) -> str`

- [ ] **Step 1: Copy the files at commit `df97d90`**

```bash
git checkout df97d90 -- src/modeling/__init__.py src/modeling/lexicon.py src/modeling/applicability_features.py config/applicability_lexicon.json tests/applicability_fixture.py tests/test_applicability_features.py
git mv config/applicability_lexicon.json src/modeling/applicability_lexicon.json
sha256sum src/modeling/applicability_lexicon.json
```

Expected: the hash in Global Constraints. Leave `applicability_training.py` and `decision_reference.py` behind.

- [ ] **Step 2: Write the failing tests**

Add `pytest.importorskip("sklearn")` above the project imports in `tests/test_applicability_features.py`, plus:

```python
def test_restored_builder_reproduces_the_fitted_matrix(corpus):
    notices, annotations, _, pairs, _ = corpus
    items = build_inputs(pairs, notices, annotations, "human")
    fitted = FeatureBuilder(load_lexicon()[0]).fit(items)
    state = json.loads(json.dumps(fitted.tfidf_state()))
    restored = FeatureBuilder.restore(load_lexicon()[0], fitted.feature_names, state)
    assert (fitted.transform(items) != restored.transform(items)).nnz == 0


def test_restore_rejects_foreign_feature_names():
    with pytest.raises(ValueError, match="feature names"):
        FeatureBuilder.restore(load_lexicon()[0], ["unknown"], {"vocabulary": {}, "idf": []})
```

`tests/test_audience_cues.py`, which runs without the extra:

```python
def test_cues_and_app_load_without_model_libraries():
    code = (
        "import sys, smartnotice.modeling.audience_cues, smartnotice.app.decisions;"
        "assert not {'sklearn', 'scipy', 'lightgbm'} & sys.modules.keys()"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_lexicon_ships_with_the_package():
    lexicon, digest = load_lexicon()
    assert "CNTT" in lexicon.majors
    assert digest == "85b63ba777478027fc2e2446f57cf69e313864873cb217186c1bee3ba9ef76e9"
```

- [ ] **Step 3: Run them**

Run: `uv run --extra ml pytest tests/test_applicability_features.py tests/test_audience_cues.py`
Expected: FAIL, `smartnotice.modeling` or `audience_cues` cannot be imported.

- [ ] **Step 4: Split the module and add `restore`**

Move `ApplicabilityInput`, everything from `_COHORT_YEAR` through `cross_features`, and their imports into `audience_cues.py` unchanged. `applicability_features.py` imports what it needs from there, so the copied tests keep their import lines. Set `DEFAULT_LEXICON_PATH = Path(__file__).with_name("applicability_lexicon.json")`.

`restore` infers `source_feature` from `source_type_email` in the names. It rebuilds `TfidfVectorizer(ngram_range=(1, 2), dtype=np.float32, vocabulary=...)` and assigns `idf_` as a float32 array. An empty vocabulary leaves `_vectorizer` as `None`. It raises `ValueError("... feature names ...")` unless the structured names followed by the `tfidf:` terms in index order equal `feature_names`.

- [ ] **Step 5: Register the package**

Add `smartnotice.modeling` to `packages`, `"smartnotice.modeling" = ["*.json"]` to `package-data`, and `!src/modeling/*.json` to `.dockerignore`. Add this owner row to `AGENTS.md` and a matching layout row to `README.md`:

`| src/modeling/ | Audience cues, applicability features, and packaged model loading |`

- [ ] **Step 6: Verify**

Run: `uv run --extra ml pytest`, then `uv build` and `uv run python -m zipfile -l dist/smartnotice-0.1.0-py3-none-any.whl`
Expected: all tests pass, and the wheel lists `smartnotice/modeling/applicability_lexicon.json`.

- [ ] **Step 7: Commit** `feat: add applicability cues and features`

---

### Task 2: Package and load a model directory

**Files:**
- Create: `src/modeling/applicability_model.py`, `tools/package_applicability_model.py`, `tests/test_applicability_model.py`

**Interfaces:**
- Consumes: `FeatureBuilder.restore`, `load_lexicon`, `ApplicabilityInput`
- Produces:

```python
class Manifest(Record):
    format_version: Literal[1] = 1
    threshold: float  # > 0 and <= 1
    class_order: list[Applicability]
    lexicon_sha256: str
    run_id: str
    training_commit: str
    library_versions: dict[str, str]
    files: dict[str, str]  # name to SHA-256


def package_run(run: Path, tau: Path, output: Path) -> Manifest: ...


class ApplicabilityModel:
    threshold: float

    @classmethod
    def load(cls, directory: Path) -> "ApplicabilityModel": ...
    def score(self, row: dict) -> tuple[float, float, float]: ...
```

`score` returns probabilities in `APPLIES`, `NOT_APPLIES`, `UNCLEAR` order.

- [ ] **Step 1: Write the failing tests**

A `run` fixture fits `FeatureBuilder` and a 5-tree `LGBMClassifier` (`n_jobs=1`, `min_child_samples=1`) on `make_corpus()`. It writes the training command's file names: `model.txt`, `tfidf.json`, `feature_names.json` (`{"final": [...]}`), and `record.json` with `run_id`, `git_commit`, `git_dirty: false`, `lexicon_sha256`, `library_versions` and `final_fit.model_class_order`. It also writes `tau.json` as `{"models": {"lightgbm": {"tau": 0.9608}}}`.

```python
def test_packaged_model_matches_the_fitted_one(run, items, expected, tmp_path):
    package_run(run.path, run.tau, tmp_path / "model")
    model = ApplicabilityModel.load(tmp_path / "model")
    assert model.threshold == 0.9608
    for item, row in zip(items, expected, strict=True):
        assert model.score(item.model_dump()) == pytest.approx(row, abs=1e-9)


def test_class_order_is_mapped_by_name(run, tmp_path):
    # reverse class_order in record.json before packaging
    assert model.score(row) == pytest.approx(tuple(reversed(original)), abs=1e-9)


@pytest.mark.parametrize("name", ["model.txt", "tfidf.json", "feature_names.json"])
def test_changed_or_missing_file_is_rejected(packaged, name):
    (packaged / name).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match=name):
        ApplicabilityModel.load(packaged)
    (packaged / name).unlink()
    with pytest.raises(ValueError, match=name):
        ApplicabilityModel.load(packaged)


def test_other_lexicon_is_rejected(packaged):
    # rewrite lexicon_sha256 in manifest.json to "0" * 64
    with pytest.raises(ValueError, match="lexicon"):
        ApplicabilityModel.load(packaged)


def test_packaging_refuses_unfit_dirty_or_existing_output(run, tmp_path):
    # final_fit null, git_dirty true, and an existing output directory each raise ValueError
```

- [ ] **Step 2: Run** `uv run --extra ml pytest tests/test_applicability_model.py`. Expected: FAIL on import.

- [ ] **Step 3: Implement the module**

The directory holds `model.txt`, `tfidf.json`, `feature_names.json` (the final list only) and `manifest.json`. `load` checks the lexicon hash and every file hash before parsing, and raises `ValueError` for each problem, including a missing or invalid manifest. `score` validates the row with `ApplicabilityInput`, calls the booster with `num_threads=1`, reorders by `class_order`, and divides by the sum.

- [ ] **Step 4: Implement the tool**

`package --run DIR --tau FILE --output DIR` calls `package_run` and prints the manifest.

`verify --model DIR --split-root DIR --heldout DIR --predictions FILE` rebuilds the held-out inputs the way `held_out_data` in `D:/HCMUS/ML/smartnotice-lgbm/reports/generated/applicability-cpu-2026-12-08/run.py` does: `test` and `domain_test` notices, `reference_only_do_not_train_on_test/annotations.jsonl`, `profiles.jsonl`, `build_pairs`, then `build_inputs(..., "human")`, limited to the keys in `sample.jsonl`. It compares scores with prediction rows where `model == "lightgbm"` and `seed == 42`, matched by document, event and profile ID. It prints the pair count and largest absolute difference, and exits 1 when a key is missing or the difference exceeds 1e-6. It prints no quality metric.

- [ ] **Step 5: Run the tests again.** Expected: PASS.

- [ ] **Step 6: Commit** `feat: package the applicability model`

---

### Task 3: Fit the model and check it against the report

This task produces a local directory and a dated record. It changes no product code.

**Files:**
- Create: `reports/validation-2026-12-25-applicability-model.md`

**Interfaces:**
- Consumes: the tool from Task 2
- Produces: `D:/HCMUS/ML/smartnotice-applicability/data/processed/applicability-model/` (ignored by Git)

- [ ] **Step 1: Create a clean training checkout**

```bash
git worktree add --detach ../smartnotice-train df97d90
cd ../smartnotice-train && uv sync --locked
```

- [ ] **Step 2: Fit**

```bash
P=D:/HCMUS/ML/smartnotice-lgbm/data/processed/applicability-v3_3-ref50
uv run smartnotice train-applicability --pairs $P/pairs.jsonl --notices $P/notices.jsonl \
  --audience-source human --audience-annotations $P/annotations.jsonl \
  --assignments D:/HCMUS/ML/smartnotice/data/annotations/split_65_15_20_v3_3_2026-11-15/assignments.jsonl \
  --seeds 42 --fit-final --output-dir reports/generated/applicability/final-2026-12-25
```

Expected: `record.json` has `git_dirty: false`, and its four input hashes equal those in `smartnotice-lgbm/reports/generated/applicability-runs/2026-11-26-lightgbm-human-ref50/record.json`. Stop if they differ.

- [ ] **Step 3: Package and verify from the feature worktree**

```bash
L=D:/HCMUS/ML/smartnotice-lgbm
uv run --extra ml python tools/package_applicability_model.py package \
  --run ../smartnotice-train/reports/generated/applicability/final-2026-12-25 \
  --tau $L/reports/generated/applicability-cpu-2026-12-08/tau.json \
  --output data/processed/applicability-model
uv run --extra ml python tools/package_applicability_model.py verify \
  --model data/processed/applicability-model \
  --split-root D:/HCMUS/ML/smartnotice/data/annotations/split_65_15_20_v3_3_2026-11-15 \
  --heldout $L/data/raw/decision/heldout-ref50-2026-12-08 \
  --predictions $L/reports/generated/applicability-cpu-2026-12-08/heldout_predictions.jsonl
```

Expected: 37,850 pairs, largest difference at most 1e-6, exit 0. If it fails, debug the moved code. Do not loosen the tolerance.

- [ ] **Step 4: Record the check**

Write the date, commits, input and artifact hashes, library versions, pair count and largest difference. State that this is a packaging check on silver labels and no new quality result, and that a person has not reviewed the vocabulary. Include no vocabulary terms.

- [ ] **Step 5: Commit** `docs: record applicability model packaging check`. Confirm with `git status --short` that no model file is staged. Leave removal of `smartnotice-train` to the project owner.

---

### Task 4: Decide labels and choose questions

**Files:**
- Create: `src/app/questions.py`, `tests/test_questions.py`
- Modify: `src/app/contracts.py`, `src/app/decisions.py`, `docs/openapi.json`, `tests/test_tracker.py:91-122`

**Interfaces:**
- Consumes: `extract_audience_cues`, `cross_features`, `load_lexicon`, `fold_text`
- Produces, in `contracts.py`:

```python
ProfileField = Literal["cohort", "degree_level", "major", "program", "status"]
Confirmation = Literal["yes", "no", "unsure"]


class Option(Record):
    value: str
    label: str


class Decision(Record):  # adds
    lean: Literal["APPLIES", "NOT_APPLIES"] | None = None


class Question(Record):
    field: ProfileField | Literal["applies"]
    prompt: str
    options: list[Option] = []


class Answer(Record):
    version: int
    field: ProfileField | Literal["applies"]
    value: Year | Code


class Evidence(Fields):  # adds
    confirmation: Confirmation | None = None


class Task(Evidence):  # adds
    prediction: Decision | None = None
```

- Produces, in `questions.py`: `PROFILE_OPTIONS: dict[ProfileField, list[Option]]` (no `cohort` key), `choose_question(task: Evidence, row: dict) -> Question`, `normalize_profile(profile: Student) -> Student`
- Produces, in `decisions.py`: `LightGBMAdapter(score, threshold: float = 0.0)`, `assess(task: Evidence, profile: Student, predict: Predictor) -> Task` (signature unchanged)

- [ ] **Step 1: Write the failing tests**

A helper `evidence(**changes) -> Evidence` returns a valid web task with audience `["K24"]` and no conditions. `fixed(*p)` returns `LightGBMAdapter(lambda row: p, threshold=0.9608)`.

```python
@pytest.mark.parametrize(
    ("scores", "label", "lean"),
    [
        ((0.9608, 0.0192, 0.02), "APPLIES", None),
        ((0.02, 0.97, 0.01), "NOT_APPLIES", None),
        ((0.96, 0.02, 0.02), "UNCLEAR", "APPLIES"),
        ((0.02, 0.96, 0.02), "UNCLEAR", "NOT_APPLIES"),
        ((0.3, 0.1, 0.6), "UNCLEAR", None),
        ((0.45, 0.45, 0.1), "UNCLEAR", None),
    ],
)
def test_threshold_and_lean(scores, label, lean):
    decision = fixed(*scores)({})
    assert (decision.label, decision.lean, decision.provider) == (label, lean, "lightgbm")
    assert decision.confidence == max(scores)


def test_mail_without_audience_skips_the_model():
    def fail(row):
        raise AssertionError

    task = assess(evidence(source="email", audience=[]), Student(), fail)
    assert (task.decision.label, task.decision.provider) == ("APPLIES", "mail-recipient")
    assert task.question is None
    task = assess(evidence(source="email", audience=[], conditions=["đủ tín chỉ"]), Student(), fail)
    assert (task.decision.label, task.question.field) == ("UNCLEAR", "applies")


def test_mail_with_audience_and_web_without_audience_use_the_model():
    for changes in ({"source": "email"}, {"audience": []}):
        task = assess(evidence(**changes), Student(), fixed(0.98, 0.01, 0.01))
        assert task.decision.provider == "lightgbm"


@pytest.mark.parametrize(
    ("audience", "profile", "field"),
    [
        (["sinh viên K24"], {}, "cohort"),
        (["sinh viên K24 ngành CNTT"], {}, "cohort"),
        (["sinh viên K24 ngành CNTT"], {"cohort": 2024}, "major"),
        (["sinh viên K24 ngành CNTT"], {"cohort": 2020}, "applies"),
        (["học viên cao học"], {}, "degree_level"),
        (["sinh viên chất lượng cao"], {}, "program"),
        (["sinh viên trừ diện bảo lưu"], {}, "status"),
        (["sinh viên năm nhất"], {}, "applies"),
        (["sinh viên lớp 22CTT1"], {}, "applies"),
        ([], {}, "applies"),
    ],
)
def test_question_order(audience, profile, field):
    task = assess(evidence(audience=audience), Student(**profile), fixed(0.1, 0.1, 0.8))
    assert task.question.field == field


def test_confirmation_copy():
    def ask(**changes):
        return assess(evidence(**changes), Student(cohort=2024), fixed(0.1, 0.1, 0.8)).question

    quoted = ask(audience=["sinh viên Khoa Toán"], conditions=["đủ tín chỉ"])
    assert quoted.prompt == (
        'Thông báo ghi: "sinh viên Khoa Toán"\nĐiều kiện: "đủ tín chỉ"\n'
        "Việc này có áp dụng cho bạn không?"
    )
    assert ask(audience=[]).prompt == (
        "Thông báo không nêu đối tượng.\nViệc này có áp dụng cho bạn không?"
    )
    assert [(o.value, o.label) for o in quoted.options] == [
        ("yes", "Có"),
        ("no", "Không"),
        ("unsure", "Chưa chắc"),
    ]


def test_students_answer_decides_and_keeps_the_prediction():
    model = fixed(0.01, 0.98, 0.01)
    task = assess(evidence(confirmation="yes"), Student(), model)
    assert task.decision == Decision(label="APPLIES", provider="student")
    assert (task.prediction.label, task.prediction.provider) == ("NOT_APPLIES", "lightgbm")
    assert assess(evidence(confirmation="no"), Student(), model).decision.label == "NOT_APPLIES"
    task = assess(evidence(confirmation="unsure"), Student(), fixed(0.1, 0.1, 0.8))
    assert (task.decision.label, task.question, task.prediction) == ("UNCLEAR", None, None)


def test_options_cover_the_lexicon_and_normalize_names():
    lexicon, _ = load_lexicon()
    for field, codes in (("major", lexicon.majors), ("program", lexicon.programs)):
        assert [o.value for o in PROFILE_OPTIONS[field]] == [*codes, "OTHER"]
    profile = normalize_profile(Student(major=" công nghệ  thông tin", program="clc"))
    assert (profile.major, profile.program) == ("CNTT", "CLC")
    assert normalize_profile(Student(major="Toán học")).major == "Toán học"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cohort", 24),
        ("cohort", "2024"),
        ("degree_level", "phd"),
        ("status", "yes"),
        ("applies", "maybe"),
        ("applies", 2024),
        ("major", 2024),
        ("major", " "),
    ],
)
def test_answer_value_must_fit_its_field(field, value):
    with pytest.raises(ValidationError):
        Answer(version=1, field=field, value=value)
```

- [ ] **Step 2: Run** `uv run --extra ml pytest tests/test_questions.py`. Expected: FAIL on import.

- [ ] **Step 3: Implement the contracts**

`Answer` validates in a `model_validator`: `applies` accepts the `Confirmation` values, and any other field must build a valid `Student`.

- [ ] **Step 4: Implement `questions.py`**

`choose_question` builds an `ApplicabilityInput` from the row, reads cues with a lexicon loaded once per process, and applies the spec's order. If `any_conflict` is set, confirm. Otherwise ask the first field whose `<field>_required_but_unknown` is set, skipping cohort when the cues hold neither a listed year nor a bound. Quote several audience spans on one line, separated by `; `. Use this copy:

| Field | Prompt | Options |
|---|---|---|
| `cohort` | `Bạn nhập học năm nào?` | none |
| `degree_level` | `Bạn đang học bậc nào?` | `undergraduate` Đại học, `master` Thạc sĩ, `doctoral` Tiến sĩ |
| `major` | `Bạn học ngành nào?` | `CNTT` Công nghệ thông tin, `HOA_HOC` Hóa học, `KTMT` Kỹ thuật máy tính, `TTNT` Trí tuệ nhân tạo, `TCNH` Tài chính - Ngân hàng, `OTHER` Khác |
| `program` | `Bạn học chương trình nào?` | `TCTA` Tăng cường tiếng Anh, `CLC` Chất lượng cao, `VIET_PHAP` Việt - Pháp, `TIEN_TIEN` Tiên tiến, `DAI_TRA` Đại trà, `DE_AN` Đề án, `CHUAN` Chuẩn, `OTHER` Khác |
| `status` | `Tình trạng học tập của bạn là gì?` | `active` Đang học, `on_leave` Bảo lưu, `suspended` Đình chỉ học tập, `defended` Đã bảo vệ, `graduated` Đã tốt nghiệp |

`normalize_profile` maps a major or program to its lexicon code when the folded text equals the code or one of its forms, and leaves other text as entered.

- [ ] **Step 5: Implement `decisions.py`**

`assess` gets the mail or model decision first, inside `model_errors()` as today. For `yes` or `no` it moves that decision to `prediction` and sets the student's. It chooses a question only when the label is `UNCLEAR` and `confirmation` is `None`. `demo_decision` keeps its private `_cohorts` helper.

- [ ] **Step 6: Update the existing contract checks**

In `tests/test_tracker.py`, the two tests at lines 91 and 105 assert that no question remains. Change them to expect `question["field"] == "applies"` for each task that stays `UNCLEAR` and `None` for the others. Keep every other assertion. Then run `uv run python tools/export_openapi.py`.

Run: `uv run --extra ml pytest`
Expected: PASS. Posting an `applies` answer works from Task 5 on.

- [ ] **Step 7: Commit** `feat: choose a question for unclear tasks`

---

### Task 5: Record answers in the timeline and API

**Files:**
- Modify: `src/app/timeline.py` (`_revise`, `merge`, `answer`, `replace_profile`), `src/app/api.py` (new route, version `1.4.0`), `docs/openapi.json`, `docs/tracker.md`
- Test: `tests/test_applicability_answers.py`

**Interfaces:**
- Consumes: Task 4's contracts, `assess`, `normalize_profile`, `PROFILE_OPTIONS`
- Produces: `POST /v1/events/{event_id}/answer` accepting every `Answer.field`; `GET /v1/profile-options -> dict[ProfileField, list[Option]]`, which needs no session

- [ ] **Step 1: Write the failing tests**

Use a `TestClient` around `create_app(predict=...)` and an `answer(event, field, value)` helper that posts the displayed version. Unless named otherwise the predictor is `fixed(0.1, 0.1, 0.8)`. Notices use the demo format.

```python
def test_confirmation_decides_one_task_and_can_be_changed(api):
    # two tasks, both with audience "Sinh viên Khoa Toán"
    first = answer(event, "applies", "yes")
    assert first["decision"] == {"label": "APPLIES", "provider": "student", "confidence": None, "lean": None}
    assert other_task["decision"]["label"] == "UNCLEAR"
    assert board["changes"][-1]["kind"] == "reassessed"
    second = answer(first, "applies", "no")
    assert second["decision"]["label"] == "NOT_APPLIES"
    third = answer(second, "applies", "unsure")
    assert (third["decision"]["provider"], third["question"]) == ("lightgbm", None)
    assert answer(third, "applies", "yes")["decision"]["label"] == "APPLIES"


def test_answers_are_refused_when_stale_or_not_asked(api):
    # each returns 409 and leaves GET /v1/timeline unchanged:
    # an old version; field "major" while "cohort" is asked;
    # "applies" on a firm, unanswered APPLIES task


def test_profile_question_can_be_answered_for_one_task_only(api):
    # audience K24 asks "cohort"; answering "applies"/"yes" leaves board["profile"]["cohort"] None


def test_answer_survives_a_date_change_but_not_new_wording(api):
    # answer yes, then repost the action in the same stream:
    # new "Hạn" date -> provider "student"
    # audience "sinh viên  khoa toán" (case and spacing only) -> provider "student"
    # audience "Sinh viên Khoa Lý" -> confirmation None and question["field"] == "applies"
    # separately: an added "Nếu đủ tín chỉ" field -> confirmation None


def test_merge_keeps_the_target_answer_only(api):
    # target answered "yes", folded task answered "no", same audience -> target stays APPLIES/student
    # target unanswered, folded task answered "yes" -> merged confirmation None


def test_profile_change_leaves_a_confirmed_task_decided(api):
    # confirm "no"; PUT /v1/profile {"cohort": 2024}; decision still NOT_APPLIES/student


def test_rescoring_records_label_changes_only():
    # predictor: confidence depends on cohort, label is always UNCLEAR; 20 tasks
    for cohort in range(2000, 2030):
        assert put_profile(cohort).status_code == 200
    assert len(board["changes"]) == 20
    assert {e["version"] for e in board["events"]} == {1}
    assert board["events"][0]["decision"]["confidence"] == expected_for(2029)


def test_workspace_saved_before_answers_existed_still_loads():
    # dump a snapshot; delete confirmation, prediction, lean and question.options; set question None
    tracker = Timeline.restore(Snapshot.model_validate(old), predict)
    tracker.answer(event_id, Answer(version=1, field="applies", value="yes"))
    assert tracker.events[event_id].decision.provider == "student"


def test_profile_names_become_codes(api):
    board = api.put("/v1/profile", json={"major": "Công nghệ thông tin"}).json()
    assert board["profile"]["major"] == "CNTT"


def test_follow_up_mail_keeps_the_thread_audience(api):
    # mail 1 names K24; mail 2, same stream, later date, repeats the action with only a new "Hạn"
    assert task["audience"] == ["K24"] and task["decision"]["provider"] == "lightgbm"


def test_failed_rescoring_keeps_profile_answer_and_labels():
    # predictor raises RuntimeError once cohort is set
    assert response.status_code == 503
    assert api.get("/v1/timeline").json() == before


def test_confirmed_task_reaches_the_calendar():
    assert [t.id for t in subscribed(tasks)] == [confirmed_id]


def test_profile_options_are_public(api):
    options = client_without_session.get("/v1/profile-options").json()
    assert options["major"][-1] == {"value": "OTHER", "label": "Khác"}
```

- [ ] **Step 2: Run** `uv run --extra ml pytest tests/test_applicability_answers.py`. Expected: FAIL.

- [ ] **Step 3: Implement the timeline changes**

- `answer`: for `applies`, raise `Conflict` when the label is firm and there is no recorded answer. Otherwise set `confirmation`, call `assess`, and commit one `reassessed` update with the next version. An identical answer changes nothing. Profile fields keep the present check.
- `_revise`: carry `old.confirmation` into the candidate when the folded audience and condition lists are equal. Compare after inherited `basis` values are applied.
- `merge`: set `"confirmation": None` in the overrides for the folded evidence.
- `replace_profile`: normalize the profile first. Commit updates for tasks whose decision label or provider changed. After that commit succeeds, replace the other changed tasks at their current version.

- [ ] **Step 4: Add the route and regenerate the contract**

Run: `uv run python tools/export_openapi.py`

- [ ] **Step 5: Update `docs/tracker.md`**

Rewrite the scorer and question paragraphs under "Connect the selected models" and the `answer` row of the API table. Add the new route. Cover the decision order, the two question kinds, when an answer is dropped, `lean` and `prediction`, and silent rescoring.

- [ ] **Step 6: Run** `uv run --extra ml pytest` and `uv run pytest`. Expected: both pass, the second with the model tests skipped.

- [ ] **Step 7: Commit** `feat: record applicability answers`

---

### Task 6: Load the model at startup

**Files:**
- Modify: `src/app/decisions.py`, `src/app/api.py` (module-level `app`), `Dockerfile`, `MANIFEST.in`, `README.md`, `docs/tracker.md`
- Create: `compose.model.yaml`
- Test: `tests/test_model_setting.py`

**Interfaces:**
- Consumes: `ApplicabilityModel.load`, `LightGBMAdapter`
- Produces: `predictor_from_env() -> Predictor` in `decisions.py`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_model_uses_demo_rules(monkeypatch, value):
    # set or delete SMARTNOTICE_APPLICABILITY_MODEL
    assert predictor_from_env() is demo_decision


def test_valid_directory_scores_with_its_threshold(monkeypatch, packaged):
    predictor = predictor_from_env()
    assert isinstance(predictor, LightGBMAdapter) and predictor.threshold == 0.9608
    assert predictor(row).provider == "lightgbm"


def test_invalid_directory_stops_startup(monkeypatch, tmp_path):
    # point at a missing directory
    with pytest.raises(ValueError, match="SMARTNOTICE_APPLICABILITY_MODEL"):
        predictor_from_env()


def test_missing_extra_is_named(monkeypatch, packaged):
    monkeypatch.setitem(sys.modules, "lightgbm", None)
    # also drop smartnotice.modeling.applicability_model from sys.modules
    with pytest.raises(ValueError, match="ml extra"):
        predictor_from_env()
```

Move the `run` and `packaged` fixtures from Task 2 into `tests/applicability_fixture.py` as helper functions so both files share them. Import scikit-learn and LightGBM inside those functions.

- [ ] **Step 2: Run** `uv run --extra ml pytest tests/test_model_setting.py`. Expected: FAIL on import.

- [ ] **Step 3: Implement**

Import `applicability_model` inside `predictor_from_env`. Pass `predict=predictor_from_env()` in the module-level `create_app` call only, so tests that build their own app stay independent of the environment.

- [ ] **Step 4: Change the container**

Add `--extra ml` to both `uv sync` lines, and install `libgomp1` in the runtime stage with `apt-get install -y --no-install-recommends`, removing the package lists in the same layer. `compose.model.yaml` sets `SMARTNOTICE_APPLICABILITY_MODEL: /model` and mounts `${SMARTNOTICE_MODEL_DIR:?set the model directory}:/model:ro`. Add the file to `MANIFEST.in`.

- [ ] **Step 5: Document** the setting and both start commands in `README.md` and `docs/tracker.md`:

```powershell
$env:SMARTNOTICE_APPLICABILITY_MODEL = "data/processed/applicability-model"
uv run --extra ml uvicorn smartnotice.app.api:app --port 8000
docker compose -f compose.yaml -f compose.model.yaml up --build
```

State that the directory derives from participant mail and must not be shared before a person reviews its vocabulary.

- [ ] **Step 6: Verify**

Run the full tests, then start the service with the directory from Task 3 and check `/health`. Docker is not installed on the present machine. Where it is available, build the image, import 60 tasks and record `docker stats` memory against the 512 MB limit. Otherwise report the container check as not run.

- [ ] **Step 7: Commit** `feat: load the applicability model at startup`

---

### Task 7: Ask in the dashboard

**Files:**
- Modify: `src/app/static/app.js`, `src/app/static/style.css`

**Interfaces:**
- Consumes: `task.question`, `task.confirmation`, `task.prediction`, `task.decision.lean`, `GET /v1/profile-options`, the answer route

- [ ] **Step 1: Replace the question block in the task pane** (`app.js:208-219`)

For an open task:

| State | Show |
|---|---|
| Profile question | Prompt, then a year input or a select of `question.options`, and `Trả lời`. A second button, `Chỉ trả lời cho việc này`, swaps in the confirmation buttons. |
| `applies` question, or `UNCLEAR` with neither a question nor an answer | The prompt, or `Việc này có áp dụng cho bạn không?` when there is none, and `Có`, `Không`, `Chưa chắc` |
| Recorded answer | `Bạn đã trả lời: Có` (or the matching label) and `Đổi câu trả lời`, which swaps in the confirmation buttons |

With `decision.lean`, add `Gợi ý của mô hình: có thể áp dụng` or `Gợi ý của mô hình: có thể không áp dụng` above the confirmation buttons. Send the year as a number and every other value as a string. Render prompts with `white-space: pre-line` and through `el()`, so notice text is never parsed as HTML.

- [ ] **Step 2: Name who decided** in the line under the evidence

`student`: `Bạn đã xác nhận`, followed by the prediction's provider, label and confidence. `mail-recipient`: `Áp dụng vì thư được gửi cho bạn; thư không nêu đối tượng`, or for `UNCLEAR`, `Thư không nêu đối tượng nhưng có điều kiện`. Other providers keep the present text.

- [ ] **Step 3: Extend the profile dialog**

Add selects for the four option fields, each starting with an empty `Chưa cung cấp`, filled from `/v1/profile-options` and the current profile. A stored major or program outside the list appears as its own selected option. Save all five fields in one `PUT /v1/profile`, sending `null` for empty ones.

- [ ] **Step 4: Check in a browser**

Start the service from Task 6 on an empty session and post these synthetic notices:

```text
Đăng ký học phần | K24 | Hạn 18/12/2026
Nộp đơn | Học viên cao học | Hạn 19/12/2026
Khảo sát | Sinh viên Khoa Toán | Hạn 20/12/2026
```

For each control in Step 1, confirm that the label, the "To review" count and the change history update. Check that an answer survives a new date, that a saved workspace with an old `UNCLEAR` task offers confirmation, that keyboard focus reaches every control, and that the pane fits a 390-pixel width. Repeat once without the model setting. LightGBM learned from prose, so a firm label on these lines is acceptable. If no line is `UNCLEAR`, use demo rules to exercise the controls.

- [ ] **Step 5: Final checks**

Run the full tests with and without the `ml` extra, `uv run smartnotice demo`, `uv lock --check`, `uv build` and `git diff --check`. Check `git diff --stat origin/main` for model files, predictions or corpus text.

- [ ] **Step 6: Commit** `feat: ask applicability questions in the dashboard`

Tell the owner of `feat/frontend` that `question.field` has new values, and that `confirmation`, `prediction` and `lean` are new.
