# SmartNotice

SmartNotice extracts tasks, dates, and the students they apply to from Vietnamese academic notices. The student tracker shows tasks in a timeline and follows later changes. The data workflow turns voluntarily supplied email and public web notices into redacted text, evidence spans, and event/profile examples for annotation and analysis.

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

## Run the student tracker

Start the dashboard and FastAPI service from the repository root.

```powershell
uv run uvicorn smartnotice.app.api:app --no-access-log
```

Open [the timeline](http://127.0.0.1:8000/) and go to `Hộp tin`. Open `Đăng ký học phần` and enter `2025` for the admission year. Under `Nguồn tin`, select `Mô phỏng nhận tin` for `Website trường` to see the registration deadline and eligibility change. The [tracker guide](docs/tracker.md) covers the synthetic demo, event changes, calendar subscriptions, local watchers, accounts and login, the [applicability model](docs/tracker.md#load-the-applicability-model), the optional language model that [turns requirements into questions](docs/tracker.md#turn-requirements-into-questions), model interfaces and Docker setup. The [OpenAPI contract](docs/openapi.json) defines requests and responses.

The command above runs the in-memory demo by default. To let users register and keep a timeline, [create a data key file](docs/tracker.md#manage-accounts-and-login) first. With a stored timeline, students can pair a computer from `Nguồn tin`, select a folder or Gmail label, and review redacted text before sending it for task extraction. [Connect mail from your computer](docs/tracker.md#connect-mail-from-your-computer)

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

For a reviewed curated snapshot, freeze grouped 65/15/20 assignments and reserve a separate web holdout:

```powershell
uv run python tools/freeze_curated_split.py --input path/to/reviewed-snapshot --output data/processed/frozen-v1
```

Use `--previous data/processed/frozen-v1` with a cumulative reviewed snapshot and a new output directory when adding documents. Follow the [split procedure](docs/data-splitting.md) for input review, stratification, gold-test preparation and extensions.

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

## Train the models

The [training guide](docs/training.md) lists the code, evaluation and environment for every model in the report.

## Train span candidate filters

Install the optional model dependencies with `uv sync --locked --extra ml`, or install the wheel with its `ml` extra. The separate `smartnotice-candidates` command keeps data collection, preparation and annotation usable without the model dependencies. Training requires a frozen snapshot and a completed span review ledger. It tunes Logistic Regression, Random Forest and LightGBM with grouped cross-validation inside train, refits them on train, and records validation predictions and metrics at the selected thresholds. Add `--development-folds 5` to tune with grouped K-fold on train plus validation and refit on both. [Evaluation protocol](docs/evaluation.md#compare-span-candidate-filters)

```sh
uv run --extra ml smartnotice-candidates train --snapshot data/interim/frozen-snapshot --reviews data/annotations/span-reviews.jsonl --output reports/generated/candidate-run
uv run --extra ml smartnotice-candidates evaluate --models reports/generated/candidate-run/models.pkl --snapshot data/interim/frozen-snapshot --reviews data/annotations/span-reviews.jsonl --split test --output reports/generated/candidate-test
uv run --extra ml smartnotice-candidates predict --models reports/generated/candidate-run/models.pkl --notices data/interim/notices.jsonl --output reports/generated/candidate-predictions.jsonl
```

Add `--tune-thresholds-on-validation` to `train` to select the thresholds that maximize validation exact typed-span F1. Use a reserved split to measure the resulting filters. Evaluate the reserved web group with `--split domain_test`. Prediction returns offsets, proposed labels and decisions for Logistic Regression, Random Forest and LightGBM without annotations, with a provenance report beside the predictions. Keep checkpoints and predictions private. Load only model files produced by a trusted local training run. For a software smoke test, generate an invented snapshot with `uv run python tools/create_candidate_demo.py reports/generated/candidate-fixture` and pass its `span-reviews.jsonl` and `--synthetic` to train.

## Train the applicability model

Run grouped cross-validation with pairs from the train and validation splits.

```powershell
uv run --extra ml smartnotice train-applicability --pairs path/to/train-validation-pairs.jsonl --notices path/to/notices.jsonl --assignments path/to/assignments.jsonl --audience-source human --audience-annotations path/to/events.jsonl
```

LightGBM is the default. Add `--model logreg` to run multinomial logistic regression on the same features and folds. `--fit-final` saves `model.txt` for LightGBM or `model.json` for logistic regression.

Use the prepared notices and reviewed assignments for the pair snapshot. Use `--audience-source predicted` with aligned predicted annotations or `--audience-source none` for event text alone. Compare source mixes with `--train-sources`, sample nested web groups with `--learning-curve`, and toggle the feature blocks with `--no-tfidf` and `--no-source-feature`. The [data contract](docs/interface.md#train-applicability-features) defines the saved artifacts and how to read their silver-label scores.

## Train BamiBERT on the LightGBM reference folds

Rebuild the shared sample from the local v3.3 release. The recovery script verifies the exact 93,650 pairs and the five group folds per seed against the report. Keep the generated data in private workspace storage. [Ref50 data and runtime contract](docs/interface.md#train-bamibert-on-the-lightgbm-reference-folds)

~~~powershell
uv run --locked --extra ml python tools/recover_bamibert_ref50.py --split-dir data/annotations/split_65_15_20_v3_3_2026-11-15 --output data/processed/applicability-v3_3-ref50-seed42
~~~

After setting up the pinned local checkpoint and a CUDA runtime, run training on all fit pairs in each of the 15 folds.

~~~powershell
uv run --no-sync --offline --cache-dir .uv-cache python tools/train_bamibert_ref50.py --split-dir data/annotations/split_65_15_20_v3_3_2026-11-15 --snapshot data/processed/applicability-v3_3-ref50-seed42 --checkpoint tmp/bamibert-checkpoint --output reports/generated/applicability/ref50-bamibert-cv
uv run --no-sync --offline --cache-dir .uv-cache python tools/score_bamibert_ref50.py --snapshot data/processed/applicability-v3_3-ref50-seed42 --run reports/generated/applicability/ref50-bamibert-cv
~~~

## Find the files

| Path | Purpose |
|---|---|
| `data/raw/` | Immutable source bytes and a local collection manifest |
| `data/interim/` | Redacted notices, reference dates, and sentence offsets |
| `data/processed/` | Grouped split assignments and silver applicability pairs |
| `data/annotations/` | Label Studio configuration and canonical annotation examples |
| `src/agent/` | Read-only mail connectors, local redaction, pairing and upload from the student's computer |
| `src/collectors/` | Consented local email import, robots-aware HTML collection, and university page adapters |
| `src/parsers/` | MIME body extraction and HTML table conversion |
| `src/preprocessing/` | Privacy filtering, segmentation, date helpers, and grouped splitting |
| `src/labeling/` | Annotation validation, Label Studio exchange, and audience rules |
| `src/modeling/` | Extraction and applicability models: features, training, metrics, and packaged model loading |
| `notebook/bamibert pipeline test/` | BamiBERT extraction experiments with aggregate scores and reports |
| `src/app/` | Tracker API, dashboard, timeline, accounts, and source polling |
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
- [Tracker guide](docs/tracker.md) and [application design](docs/system-design-2026-12-22.md)
- [Dated implementation plan](docs/project-plan-2026-10-20.md)
- [Validation record](reports/validation-2026-10-20.md) and [preparation handoff check](reports/validation-2026-11-04.md)
- [Writing guide](docs/WRITING_GUIDE.md)

Team names, student IDs, and submission URLs belong in the submission materials. No team identity or public deployment URL is supplied with this workspace.
