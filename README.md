# SmartNotice

SmartNotice prepares Vietnamese academic notices for extracting tasks, dates, and the students they apply to. The data workflow turns voluntarily supplied email and public web notices into redacted text, evidence spans, and event/profile examples for annotation and analysis.

## Install and run

Run commands from the repository root. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if it is absent.

```powershell
uv sync --locked --all-groups
uv run smartnotice demo
uv run pytest
uv run ruff check .
uv run python tools/run_notebooks.py
```

The demo reads synthetic Vietnamese notices from `data/raw/examples/`. Its corpus counts exercise the workflow; they do not measure model quality or real collection progress.

Open the three notebooks with:

```powershell
uv run jupyter lab
```

## Prepare your data

Import one email with a non-identifying reference to its consent record:

```powershell
uv run smartnotice collect-email path/to/notice.eml --consent-ref consent-001
```

The input can also be a directory of `.eml` files when the consent reference covers the whole selection. The collector preserves source bytes and deduplicates identical imports.

For websites, supply the notice URL and its body selector. The [collection protocol](docs/collection.md) explains robots rules, publication dates, grouping, and the reserved web holdout.

```powershell
uv run smartnotice collect-web "https://your-university.edu.vn/notice" --selector "article" --reference-date 2026-10-20
uv run smartnotice prepare
uv run smartnotice split
uv run smartnotice quality
uv run smartnotice privacy-review-queue
```

The URL above illustrates the command syntax. Choose a verified public notice and its actual selector before collection. The collector fetches explicit URLs; it does not discover links.

Preparation retains redacted URLs in `text` and copies them to `attachments`. To configure identifiers and reviewed public contacts, copy [the empty privacy template](config/privacy_rules.example.json) into private storage and pass it explicitly:

```powershell
uv run smartnotice prepare --privacy-rules data/raw/privacy_rules.json
```

To keep valid notices when a source is empty or cannot be parsed, add `--errors-output data/interim/preparation_errors.jsonl`. The command writes safe source references for review, reports both counts, and exits nonzero when sources fail. The [data contract](docs/interface.md#trace-a-document) defines failure codes and which errors stop the batch.

The default masks all email addresses except explicit `public_emails`. Add `--email-policy legacy` only to reproduce the supplied cleaner's domain/local-part rules. The [collection protocol](docs/collection.md#review-email-retention) describes their precedence and review limits. To list addresses those old rules would retain without importing the corpus:

```powershell
uv run smartnotice audit-email-policy path/to/emails --privacy-rules data/raw/privacy_rules.json --output-dir reports/generated/email-policy
```

This writes a private `allowed_emails.csv` with reasons and source counts, plus `audit_metadata.json` with source/configuration/code hashes. It prints aggregates only. The list is for review; it does not approve addresses for publication.

`privacy-review-queue` writes a private worklist of prepared text that lacks human clearance. Complete each row's `approval` object after reading the text and add it to `data/annotations/provider_approvals.jsonl`. The [data contract](docs/interface.md#keep-model-suggestions-and-human-reviews-traceable) defines these records. Then export the cleared notices:

```powershell
uv run smartnotice export-tasks
```

Import the exported tasks and `data/annotations/label_studio.xml` into your Label Studio instance. Follow the [annotation protocol](docs/annotation.md) to convert completed annotations, review date normalization, and derive applicability labels. Raw sources and generated corpus files are excluded from Git. Review redacted text for remaining personal information before sharing it.

To pre-label a synthetic notice with your configured Gemini or Featherless model:

```powershell
uv run smartnotice suggest-labels --notices data/interim/demo/notices.jsonl --doc-id 0d497e6fefde3daed7eb --provider gemini --output data/annotations/review_tasks.json
```

Run the demo first to prepare that fixture. The [LLM labeling procedure](docs/llm-labeling.md) explains `.env` configuration, batch selection, real-data approval, Label Studio review, and verified import with `import-reviewed-labels`.

## Freeze applicability data

Use the local v3.3 split release to prepare train and validation pairs with the same synthetic student profiles.

```powershell
uv run smartnotice freeze-applicability-data --split-dir data/annotations/split_65_15_20_v3_3_2026-11-15 --output data/processed/applicability-v3_3-panel32-seed42
```

Use a new output directory for each run. Keep the generated files private and out of Git. The [applicability data contract](docs/interface.md#freeze-applicability-data) describes the files and their provenance.

Build the structured comparison features from the frozen pairs and the original split release.

```powershell
uv run smartnotice build-applicability-features --split-dir data/annotations/split_65_15_20_v3_3_2026-11-15 --snapshot data/processed/applicability-v3_3-panel32-seed42 --output data/processed/applicability-v3_3-panel32-seed42-features
```

The train and validation matrices use the same column order and each row maps to its frozen pair. See the [feature contract](docs/interface.md#build-applicability-features) for the row mapping and the scope of the features.

## Train and score applicability models

Train Logistic Regression, Random Forest, and a multilayer perceptron (MLP) on the frozen feature matrix. The command scores all three on the same validation pairs with rule-derived silver labels.

```powershell
uv run smartnotice train-applicability --features data/processed/applicability-v3_3-panel32-seed42-features --output reports/generated/applicability/v3_3-structured-seeds42-44
```

Use a new output directory for each run. Keep the scores, predictions, and run record in private workspace storage. The [training contract](docs/interface.md#train-and-score-applicability-models) describes the seed settings and generated files.

Tune the MLP on three grouped folds of train, then score the selected configuration on the same validation pairs.

```powershell
uv run --locked smartnotice tune-applicability-mlp --features data/processed/applicability-v3_3-panel32-seed42-features --output reports/generated/applicability/v3_3-mlp-tuned
```

The tuning run records elapsed fit times for the folds and final refits. [Tuning contract](docs/interface.md#tune-the-applicability-mlp)

Apply a fixed confidence threshold to the saved MLP probabilities and compare the labels on the same validation pairs.

```powershell
uv run smartnotice apply-applicability-decision --run reports/generated/applicability/v3_3-structured-seeds42-44 --output reports/generated/applicability/v3_3-mlp-decision-060 --threshold 0.60
```

Pass the tuned run directory as `--run` to apply the same threshold to its predictions. Use a new output directory and keep the generated files private. [Decision contract](docs/interface.md#apply-the-decision-threshold)

## Train BamiBERT for applicability

Prepare the local runtime and pinned checkpoint, then train on the same frozen dataset used for the structured comparison. BamiBERT uses annotated event text and the synthetic profile as a text pair. [Local setup](docs/interface.md#prepare-the-local-bamibert-runtime)

```powershell
uv run --no-sync --offline --cache-dir .uv-cache smartnotice train-applicability-bamibert --split-dir data/annotations/split_65_15_20_v3_3_2026-11-15 --snapshot data/processed/applicability-v3_3-panel32-seed42 --checkpoint tmp/bamibert-checkpoint --output reports/generated/applicability/v3_3-bamibert
```

Add `--tune` to select between training the head and training the head with the last encoder block. Set a new `--output` for each run. The validation scores use every frozen validation pair. [BamiBERT training contract](docs/interface.md#train-and-score-bamibert)

```powershell
uv run --no-sync --offline --cache-dir .uv-cache smartnotice apply-applicability-decision --model bamibert --run reports/generated/applicability/v3_3-bamibert --output reports/generated/applicability/v3_3-bamibert-decision-060 --threshold 0.60
```

## Find the files

| Path | Purpose |
|---|---|
| `data/raw/` | Immutable source bytes and a local collection manifest |
| `data/interim/` | Redacted notices, reference dates, and sentence offsets |
| `data/processed/` | Grouped split assignments and silver applicability pairs |
| `data/annotations/` | Label Studio configuration and canonical annotation examples |
| `src/collectors/` | Consented local email import and robots-aware HTML collection |
| `src/parsers/` | MIME body extraction and HTML table conversion |
| `src/preprocessing/` | Privacy filtering, segmentation, date helpers, and grouped splitting |
| `src/labeling/` | Annotation validation, Label Studio exchange, and audience rules |
| `notebooks/01_data_quality.ipynb` | Missing dates, privacy review, duplicates, and split checks |
| `notebooks/02_eda.ipynb` | Email/web lengths, sentence counts, and date expressions |
| `notebooks/03_label_analysis.ipynb` | Span/role balance, argument distance, and applicability labels |
| `reports/` | Report outline, dated validation, and generated figures |
| `tests/` | Parser, privacy, collector, annotation, and split checks |

The installed Python package is `smartnotice`. The package mapping in `pyproject.toml` lets its subpackages live directly under your proposed `src/` layout.

## Read the contracts and evidence

- [GitHub Project](https://github.com/users/NgTHung/projects/2) and [collaboration workflow](docs/collaboration.md)
- [Data and annotation contract](docs/interface.md)
- [Course requirements](docs/assignment.md) and [original source documents](docs/reference/)
- [Evaluation protocol](docs/evaluation.md)
- [Dated implementation plan](docs/project-plan-2026-10-20.md)
- [Validation record](reports/validation-2026-10-20.md) and [preparation handoff check](reports/validation-2026-11-04.md)
- [Writing guide](docs/WRITING_GUIDE.md)

Team names, student IDs, and submission URLs belong in the submission materials. No team identity or public deployment URL is supplied with this workspace.
