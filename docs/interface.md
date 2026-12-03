# Data and annotation contract

Annotations need stable evidence so every extracted task can be checked against its source. SmartNotice assigns offsets to normalized, redacted text and uses document IDs to connect raw provenance, annotations, and split assignments.

The Pydantic models in [`src/schemas.py`](../src/schemas.py) define accepted fields. JSON Lines files use UTF-8, one object per line. Unknown schema fields fail validation.

## Trace a document

The raw manifest records a relative `path`, `source_type` (`email` or `web`), `source_ref`, collection time, and optional `reference_date`, `selector`, `group_id`, `domain_holdout`, `synthetic`, and `pii_names`. Email entries require a nonblank `consent_ref`; `prepare()` stops the batch when one is missing because the manifest is the last consent boundary before text enters the corpus. Paths stay beneath the manifest directory. Name lists and consent references remain in private raw storage.

A prepared Notice contains the SHA-256 of the source bytes, a `doc_id` from its first 20 hex characters, source provenance, reference date and origin, redacted `text`, sentences, a hashed group ID, holdout/synthetic flags, and privacy review metadata. Email source references contain the content hash, not a participant address or local filename.

`attachments` is an ordered list of distinct HTTP(S) or `www.` URLs, not MIME attachment files. URLs remain in `text` as annotation evidence; each stored URL must occur there. The HTML parser decodes entities once; plain-text link extraction unfolds URLs without entity decoding. Preparation filters privacy before copying URLs. Link comparison ignores scheme/host case and preserves path/query case. Missing `attachments` in older records defaults to an empty list.

URL privacy inspection splits components before decoding percent escapes, with at most eight decoding passes and strict UTF-8. Literal `+` means a space only in query components. Redaction and the private audit share this inspection. Private email addresses in query values replace those values with `REDACTED`; other query pairs retain their original encoding. Private addresses in paths, fragments, authority, or query keys replace the whole URL with `[REDACTED_URL]`. Invalid or excessive percent encoding also produces that placeholder, which is excluded from `attachments`. Sensitive query keys remain private even with literal `amp;` prefixes; this check does not decode HTML entities or introduce query separators. The audit records an uninspectable body as a failure by source hash.

`parser_warnings` contains safe MIME/charset warning codes and defaults to an empty list. `email_policy` records `all` (the default) or explicitly selected `legacy`. `privacy_rules_sha256` records the private configuration's source-byte SHA-256, or null when no file was supplied. The learned identity lists, original header fields, and configuration itself are not exported. Privacy learning from headers is local to each source; processing another email cannot change this notice's learned name list.

One raw source still produces one Notice. Email parsing retains the outer author's contribution, including inline/bottom-posted replies, and excludes quoted or forwarded contributions. It does not create separate notices or infer historical dates from recovered quotations. A source with no remaining body fails preparation. Similar documents remain available for group-safe splitting instead of being discarded by the standalone cleaner's sender/content deduplication.

HTML email quotations require a `gmail_quote` class token or a blockquote with `type="cite"`. These regions are removed before table conversion. Ordinary blockquotes retain their text. Literal strings such as `[[EMAIL_QUOTE_START]]` have no control meaning. Plain-text reply boundaries require a sender/date attribution or a consecutive, plausible email-header cluster; notice headings such as `Từ: 8h00` and `Chủ đề:` remain content.

`prepare()` defaults to stopping on a source error before replacing the notice output. Supplying `errors_output`, also exposed as CLI `--errors-output`, enables batch review: valid notices are written and rejected sources produce `PreparationFailure` JSONL. Each failure contains `manifest_line` (one-based entry position), `doc_id`, `raw_sha256`, and `reason` (`empty_notice_body`, `email_parse_failed`, or `web_parse_failed`), without source text or private filenames. The CLI reports both counts and exits nonzero when sources fail. Invalid manifest metadata, path escapes, conflicting duplicate entries, and schema errors stop the batch. Outputs cannot replace the manifest, raw sources, or privacy configuration.

Email policy comparisons normalize NFC and case-fold both local part and domain, including configured addresses. This is the project's comparison policy, not a universal mailbox-equivalence rule. Paired emphasis, quotes, equals signs, and slashes around an address remain outside its replacement span; unpaired special characters remain part of the local part. Names learned from private headers or explicit name introductions may include single-letter components. Outside an explicit name label, a phrase after `sinh viên`, `em là`, or a similar introduction is learned only when it begins with a recognized surname, and generic phrases such as `Khoa Công Nghệ Thông Tin` are never learned. This keeps audience text available to annotators. Listed names of three or more words match across diacritic forms; two-word names require their exact letters because their folded forms collide with ordinary words. Student and staff names receive the same `[NAME]` placeholder. [`names.py`](../src/preprocessing/names.py) masks unlisted names after a title or role, surname-led names after a student-style word or on a student-ID line, full names of three or more words, and two-word surname-led names alone on a line. It leaves listed public names, place context such as `đường` or `học bổng`, and generic headings readable. Unlisted given names without a title and two-word names in running text can remain visible, and a capitalized phrase can be masked in error, so the review step checks both directions. Generic eight-digit student IDs beginning with `1` or `2` are masked even when they parse as dates, unless valid calendar context immediately precedes them. The rule also matches an ID joined to a preceding word or underscore, as in a file name inside a URL, so it can alter an opaque URL token containing such a digit run. Explicit student-ID and birthdate labels remain private. Valid separated calendar dates are protected from the generic mobile-number rule; explicit phone labels take precedence. Automatic filtering always requires human privacy review.

`reference_date` comes from the email Date header or a manually verified web publication date. Collection time is not a substitute. Missing or invalid email dates remain null. Numeric dates without years can borrow the reference year and are marked inferred; relative expressions require annotation review. The date helper does not infer a year rollover.

## Keep offsets stable

Offsets are zero-based, end-exclusive Python Unicode code point indices. `text[start:end]` must equal the stored sentence or span text. Normalize Unicode to NFC, redact identifiers, and segment before exporting annotation tasks. These offsets refer to the prepared text, not raw MIME bytes or DOM positions. The raw hash and manifest preserve source provenance.

Changes to prepared text invalidate existing annotation offsets. Browser exports must match the canonical text exactly. Browser indexing can differ from Python indexing for characters outside the Basic Multilingual Plane (BMP), so normalization removes emoji in that range along with their modifiers and joiners. A space replaces an emoji only between two letters or digits. BMP symbols such as `⚠` remain. Non-emoji BMP-external characters, such as mathematical letters, remain because they can carry words; the `non_bmp_documents` count in `quality` output identifies text that still needs an offset check after import. The raw bytes keep the removed emoji, and removal can leave a space before punctuation. A body containing only such emoji fails as `empty_notice_body`.

Sentences break at line ends and at `.`, `!`, or `?` before whitespace. A period does not end a sentence after a listed title or place abbreviation (`TS`, `ThS`, `PGS`, `GS`, `KS`, `BS`, `TP`, `Tp`, `Mr`, `Mrs`, `Ms`, `Dr`, `P`, `Q`) or after a line-leading list marker such as `1.` or `a.`. Model quotes must fit inside one sentence, so this keeps phrases such as `TP. Hồ Chí Minh` quotable. Changing these rules changes sentence IDs and requires the same revalidation as a text change.

Label Studio task data also carries `attachments` and `privacy_review_required`. Spans and model suggestions continue to resolve exclusively against `text`; the URL list is metadata, not a second offset coordinate system. Changing cleaning rules requires preparing and validating affected annotations again.

## Describe an event

Each annotation contains an anonymized annotator ID, spans, events, and reviewed audience constraints. Span labels are ACTION, TIME, AUDIENCE, CONDITION, CHANNEL, and DOCUMENT. Each event references one ACTION, its argument spans, and at least one evidence sentence. Shared arguments can belong to several events. All linked spans must fit inside selected evidence sentences.

TIME arguments require START, DEADLINE, or EVENT_TIME. They may carry `normalized_date` and `inferred`. Other arguments cannot carry time metadata. An inferred date requires a reference date and a normalized value. A date interval uses separate TIME spans for its endpoints.

Each audience constraint references one AUDIENCE span and has a `scope`: `all_students`, `listed`, `implicit`, or `outside_population`. The population is university learners; institution names do not restrict it.

A `listed` constraint holds inclusion attributes: `degree_levels` (`undergraduate`, `master`, `doctoral`), `cohorts` as integer admission years or inclusive `cohort_min`/`cohort_max` bounds, `majors`, `programs`, and `statuses`. Status values come from `active`, `on_leave`, `suspended`, `defended`, and `graduated`. A constraint uses either the cohort list or the bounds. A `listed` constraint needs at least one inclusion attribute or `unrepresented=true`. An `all_students` constraint has no inclusion attributes. Both scopes may carry `excluded_statuses`. `implicit` and `outside_population` constraints carry no attributes. Validation rejects any other combination.

`unrepresented=true` records a reviewed audience requirement that profiles cannot express, such as a class code or role. Inclusion attributes combine with AND, values inside an attribute combine with OR, and separate audience branches combine with OR. Encode common exclusions in every branch. Curators resolve abbreviations to shared codes and convert years of study to admission years with the procedure in the [annotation protocol](annotation.md); the matcher only normalizes case and whitespace.

## Keep model suggestions and human reviews traceable

The LLM draft schema in `src/labeling/llm.py` contains quoted spans and events. A span specifies `span_id`, label, `sentence_id`, exact text, and an optional zero-based occurrence number. Python resolves the quote inside that sentence to canonical offsets. Missing quotes, ambiguous repeated quotes, invalid links, unsupported roles, duplicate IDs, and unlinked spans fail validation. Each ACTION has exactly one event; arguments may be shared. Empty span/event arrays represent a model prediction of no events, which also needs human checking.

`suggest-labels` writes Label Studio task JSON containing `data`, `data.proposal`, and `predictions`. `ProposalProvenance` in `src/schemas.py` owns the versioned run metadata: provider/model, run ID/time, prompt version/hash, text/source hashes, prediction hash, synthetic flag, temperature, and output-token limit. Predictions are distinct from canonical Annotation JSONL. Failures follow `LabelingFailure` and contain a document ID, provider/model, attempt time, and safe reason. Failed records cannot become review predictions.

Real notices require a `ProviderApproval` JSONL row matching the prepared-text hash, document ID, provider, recorded reviewer/time, privacy clearance, and provider-use permission. The prepared privacy flag does not satisfy this requirement. The same file is the human review ledger: `privacy_cleared` on a row matching the current text hash admits a real notice to `export-tasks`, while provider transfer also needs `provider_use_approved` and the provider's name in `providers`, which can be empty for a privacy-only review. `export-tasks` holds uncleared real notices out of its output and refuses to write when none qualify. An invalid ledger row stops either command. `privacy-review-queue` lists uncleared real notices as `PrivacyReviewItem` JSONL containing the text, its hash, review counts, and a blank `approval` template. That template fails validation until a person completes it. The queue contains prepared text, so keep it private. The [LLM review procedure](llm-labeling.md) owns the approval and provider configuration steps.

`import-reviewed-labels` compares a human Label Studio export with the original prediction task file and current Notice text. Each exported task needs exactly one completed or canceled annotation and an identifiable pseudonymous/numeric reviewer. Successful imports produce canonical annotations plus `ReviewRecord` JSONL rows. Decisions distinguish matching content (`accepted`), valid differences (`edited`), and cancellation (`skipped`). Records bind the source text, original prediction, run ID, and final annotation hash. Skipped tasks produce no annotation. This exchange records assisted review; it does not establish independent human agreement or adjudication.

## Derive applicability rows

Synthetic profiles contain a profile ID plus optional `cohort` (integer admission year), `degree_level`, `major`, `program`, and `status`, using the constraint value sets. The rule matcher evaluates one constraint in this order:

| Case | Label | `rule_reason` |
|---|---|---|
| `scope=implicit` | UNCLEAR | `implicit_audience` |
| `scope=outside_population` | NOT_APPLIES | `outside_population` |
| Profile status is in `excluded_statuses` | NOT_APPLIES | `excluded_status` |
| A known profile attribute fails a `listed` requirement | NOT_APPLIES | `mismatched_<attribute>` |
| A required profile attribute is missing | UNCLEAR | `missing_profile_attribute` |
| `unrepresented=true` | UNCLEAR | `unrepresented_requirement` |
| `scope=all_students` | APPLIES | `all_students` |
| Every `listed` requirement matches | APPLIES | `all_constraints_match` |

A profile without a status matches no exclusion and falls under `missing_profile_attribute` when the constraint lists `excluded_statuses`. The first matching row decides the label. Absence of a reviewed constraint produces UNCLEAR, and an event without an AUDIENCE argument produces UNCLEAR with `no_audience_constraint`.

An explicitly recorded target-population policy may override the missing-AUDIENCE default. `build_pairs(..., assume_all_students_without_audience=True)` and the `build-pairs --assume-all-students-without-audience` CLI flag treat an event with no AUDIENCE argument as addressing all university learners. Such rows use `assumed_all_students_no_audience`, retain `audience_policy=assume_all_students_without_audience` and `audience_default_applied=true`, and contain no invented source span. Other rows from an opted-in run record the same policy with `audience_default_applied=false`. Explicit audience constraints and missing constraint rows are unaffected. Eligibility CONDITION arguments can still change a default APPLIES result to UNCLEAR. The default API and CLI behavior remains UNCLEAR when the flag is absent. These policy fields are label provenance and must be excluded from model inputs.

Pair generation also abstains when an otherwise matching event has a CONDITION argument. CONDITION marks eligibility requirements, which the profile schema cannot resolve. A known audience mismatch remains NOT_APPLIES.

Generated pairs retain `doc_id`, event/profile IDs, original evidence text, profile fields, a label, and rule provenance. `annotation_sha256` hashes the curated annotation row and `profile_set_sha256` hashes the ordered list of profile rows, both as canonical JSON with sorted keys. They are silver labels derived from annotations, not independent human judgments. Model inputs exclude constraint fields, label provenance, and rule reasons. Assign pair splits by joining document split assignments; never split pairs independently.

## Freeze applicability data

`freeze-applicability-data` creates a fixed train and validation dataset from a frozen split release. It checks the SHA-256 values in the release's `checksums.json` for `record.json`, `assignments.jsonl`, and each split's `notices.jsonl` and `annotations.jsonl`. It verifies document coverage, prepared-text hashes, and group assignments. A group assigned to train or validation must belong entirely to that split. The command reads notice and annotation data from train and validation.

The command creates synthetic profiles from train annotations and selects 32 profiles by default. Both splits use the same selected profiles. Specify `--profile-count` or `--seed` to change the selection. The seed defaults to [`DEFAULT_SEED`](../src/preprocessing/split.py), which is 42. The usual applicability rules generate silver labels, including `UNCLEAR` for events without an AUDIENCE argument.

The new output directory contains `profiles.jsonl`, a byte-identical copy of `assignments.jsonl`, `train/pairs.jsonl`, `validation/pairs.jsonl`, and `record.json`. The record identifies `dataset_release` and maps file names to hashes in `source_sha256` and `output_sha256`. `seed`, `profile_bank_count`, `profile_count`, and `profile_set_sha256` record the selection. `label_origin` is `constraint_rule` and `assume_all_students_without_audience` is `false`. The document, event, pair, and class counts in `splits` describe the generated dataset. Keep these files private because the pairs contain prepared notice text.

## Build applicability features

`build-applicability-features` verifies the frozen pair files, profiles, assignments, and original train and validation inputs against the snapshot record. It uses linked AUDIENCE and CONDITION text from the release annotations, optional reference dates, source type, and profile attributes. The feature builder and draft Vietnamese lexicon come from [PR #23 at commit `8340811`](https://github.com/NgTHung/smartnotice/tree/8340811).

The command fits the structured column layout on train and applies it to validation. Both matrices include cue, profile, source, and profile-comparison features. TF-IDF is disabled for this export. Pair IDs, labels, rule reasons, and the constraints used to generate labels stay outside the matrices.

Each split directory contains `features.npz`, a SciPy CSR matrix, and `rows.jsonl`, in the same row order as the input pairs. Each row record has `doc_id`, `event_id`, `profile_id`, `group_id`, and the silver `label`. The top-level `feature_names.json` lists column names in matrix order. `record.json` stores matrix dimensions, input and output hashes, library versions, the lexicon hash, and the input release review status when available. Its `audience_source=human` identifies the annotation-backed input mode and keeps the release's original review status. Use a new output directory and keep these artifacts in private workspace storage.

## Train and score applicability models

`train-applicability` reads the frozen train and validation feature matrices. It verifies the recorded input hashes, matrix dimensions, row alignment, and split boundaries for documents and groups. It fits a single `MaxAbsScaler` on train and applies that transform to both matrices. All three estimators use the same scaled features.

Each seed fits scikit-learn Logistic Regression with L-BFGS, Random Forest, and a multilayer perceptron with one hidden layer of 32 units and Adam. The multilayer perceptron trains with internal early stopping disabled. The command uses fixed model settings and scores the rule-derived silver labels on validation. The default seeds are 42, 43, and 44. Use `--seeds` to supply a different list.

The weighted confusion and Macro-F1 calculation follow the evaluation code in PR #23. [Scoring implementation at commit `8340811`](https://github.com/NgTHung/smartnotice/blob/8340811/src/modeling/applicability_training.py)

The command writes three files in a new output directory.

| File | Contents |
|---|---|
| `metrics.json` | Event-weighted Macro-F1, APPLIES recall, precision, recall, and F1 by class, and a weighted confusion matrix for each model and seed. The label order is `APPLIES`, `NOT_APPLIES`, `UNCLEAR`. Confusion rows hold reference labels and columns hold predictions. Each document/event contributes total weight one across its profiles. Summaries include the mean and population standard deviation across seeds. |
| `predictions.jsonl` | One validation row per model, seed, and pair, with `doc_id`, `event_id`, `profile_id`, `group_id`, the silver `label`, the `predicted_label`, and class probabilities. |
| `record.json` | Model and seed settings, split counts, input and output SHA-256 hashes, and software versions. |

These scores measure agreement with silver labels on the fixed validation split. See the [evaluation protocol](evaluation.md#measure-applicability) for later evaluation against reviewed labels. Keep the generated files private and out of Git.

## Tune the applicability MLP

`tune-applicability-mlp` compares four predefined configurations on the frozen structured feature export. Selection uses three `GroupKFold` folds within train, keeping each document group in one fold. Each `MaxAbsScaler` fits on the training portion of its fold. All candidate fits use model seed 42. The configuration with the highest event-weighted Macro-F1 on the pooled out-of-fold predictions is selected.

The command refits the scaler and selected MLP on all of train, then scores the fixed validation pairs with silver labels. Final fits use seeds 42, 43, and 44 by default. Use `--seeds` to supply a different list for these fits. The tuned run can serve as input to `apply-applicability-decision`.

The new output directory contains `metrics.json`, `predictions.jsonl`, and `record.json` in the [training format](#train-and-score-applicability-models), with entries for MLP. It also contains `folds.jsonl`, which maps each train `group_id` to a zero-based fold, and `selection.json`, which records the selection criterion, candidate settings and scores, and elapsed fit times and warnings per fold. The run record stores the measured final fit times. Keep these outputs in private workspace storage.

## Prepare the local BamiBERT runtime

Run the setup from the repository root in PowerShell. The Windows CUDA 12.6 setup uses an isolated uv environment and pins the installed PyTorch wheel and Transformers version. Other environments can install the `bamibert` extra from `uv.lock` and supply a compatible GPU runtime. [Official PyTorch wheels](https://pytorch.org/get-started/previous-versions/)

```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path (Get-Location).Path 'tmp/part5-bamibert-venv'
uv sync --locked --no-default-groups --cache-dir .uv-cache
$bamiPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts/python.exe'
uv pip install --python $bamiPython --cache-dir .uv-cache --index https://download.pytorch.org/whl/cu126 'torch==2.8.0+cu126' 'transformers==4.57.3'
uv run --no-sync --offline --cache-dir .uv-cache python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

Download the public checkpoint from revision `57bc1340debbe4e348ec549047a763caebe4a977`. Use the directory with `--checkpoint`. All experiment inputs and outputs stay in the local workspace. The model card lists the BSD 3-Clause Clear and Qualcomm Responsible AI licenses. [Checkpoint and model card](https://huggingface.co/Qualcomm-AI-Research/BamiBERT/tree/57bc1340debbe4e348ec549047a763caebe4a977) · [BamiBERT paper](https://arxiv.org/abs/2607.02259) · [Qualcomm Responsible AI License](https://www.qualcomm.com/site/responsible-ai-license)

```powershell
$bamiRevision = '57bc1340debbe4e348ec549047a763caebe4a977'
$bamiDir = 'tmp/bamibert-checkpoint'
New-Item -ItemType Directory -Path $bamiDir -Force | Out-Null
foreach ($bamiFile in @('config.json', 'tokenizer.json', 'tokenizer_config.json', 'special_tokens_map.json', 'model.safetensors')) {
    $bamiUrl = "https://huggingface.co/Qualcomm-AI-Research/BamiBERT/resolve/$bamiRevision/$bamiFile"
    curl.exe --fail --location --retry 2 $bamiUrl --output (Join-Path $bamiDir $bamiFile)
    if ($LASTEXITCODE -ne 0) { throw "Checkpoint download failed for $bamiFile" }
}
```

## Train and score BamiBERT

`train-applicability-bamibert` verifies the frozen pair snapshot and release, then builds text pairs from annotated event evidence and synthetic profile attributes. Linked `AUDIENCE` and `CONDITION` spans supply event context. Structured constraints and rule provenance stay outside the text inputs. The tokenizer reserves space for the profile and truncates the event context to fit the 128-token limit.

The command samples up to two train pairs per event and silver label using seed 42. All frozen validation pairs are scored with the same event weights as the structured models. By default, training fits the classifier head with the encoder frozen. With `--tune`, the command compares that configuration with a model that also trains the last encoder block. It selects on three grouped train folds and refits the selected configuration for seeds 42, 43, and 44 by default. The default batch size is 32.

Each run writes the [training artifacts](#train-and-score-applicability-models) with a `bamibert` entry. `train_rows.jsonl` identifies the sampled pairs and `checkpoint/` holds the fit for the first requested seed. A tuning run also saves `selection.json` and `folds.jsonl` for the train-fold comparison. `record.json` records sample counts, source and base-checkpoint hashes, settings, and elapsed fit times. Keep the checkpoint and generated outputs in private workspace storage and out of Git.

## Apply the decision threshold

`apply-applicability-decision` reads a saved training run and verifies the recorded hashes of its metrics and predictions. It checks the selected model's labels and probabilities before scoring. The command uses the same validation pairs, seeds, and event weights as the source run. It defaults to `--model mlp`. Use `--model bamibert` for BamiBERT predictions.

The decision keeps the highest-probability label when its probability meets or exceeds the threshold and returns `UNCLEAR` below it. Ties follow the label order `APPLIES`, `NOT_APPLIES`, `UNCLEAR`. The threshold defaults to 0.60 and stays fixed throughout the run. The command uses the selected model's saved probabilities directly.

Each run writes three files to a new output directory.

| File | Contents |
|---|---|
| `metrics.json` | Source model summaries and the event-weighted scores for the selected model after the decision rule. The scores use the source validation set's rule-derived silver labels. |
| `predictions.jsonl` | Selected model rows with the original probabilities and the final `predicted_label`. `original_predicted_label` records the source label, `confidence` records the highest original probability, and `changed_to_unclear` identifies a label that the rule changed to `UNCLEAR`. |
| `record.json` | Source run provenance, threshold, and hashes for the input and generated files. |

Keep the generated outputs in private workspace storage and out of Git.

## Separate evaluation groups

Source threads and manually assigned template groups merge with exact/near text duplicates. Similarity uses normalized character sequences with the threshold passed to `split`; transitive matches form one group. The seeded allocator targets 70/15/15 by document count but cannot guarantee exact proportions or nonempty small splits.

Any group containing a reserved web notice is removed from the ordinary pool. Its web documents receive `domain_test`; related email receives `excluded`. Each assignment records its `seed` and `similarity`. Persist assignments and review group merges before training. Synthetic flags travel with every notice and derived pair.
