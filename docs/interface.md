# Data and annotation contract

Annotations need stable evidence so every extracted task can be checked against its source. SmartNotice assigns offsets to normalized, redacted text and uses document IDs to connect raw provenance, annotations, and split assignments.

The Pydantic models in [`src/schemas.py`](../src/schemas.py) define accepted fields. JSON Lines files use UTF-8, one object per line. Unknown schema fields fail validation.

The [tracker API](tracker.md) uses these preparation and evidence rules for its predictions. Its [OpenAPI contract](openapi.json) defines tracker requests and responses separately from corpus annotations.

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

## Validate candidate targets

A `SpanCandidate` proposes one `proposed_label` from the six span labels at `[start, end)` in a prepared Notice. Its `text_sha256` hashes the exact UTF-8 prepared text. The position and label identify one candidate within a document, text version, and generator version. Multiple rules proposing that pair contribute to the same `rule_ids` list. Matches at different positions or with different labels remain distinct.

`project_annotation_spans` reads `doc_id` and `spans` from the original annotation JSON object. It checks unique span IDs, supported labels, bounds, and exact substring equality. It leaves event and audience metadata outside the span projection. Event callers continue to validate the full annotation.

A `SpanReview` records a human check of all six span labels for the document, including omitted spans. It contains `doc_id`, `text_sha256`, `annotation_sha256`, a pseudonymous `reviewer_id`, a timezone-aware `reviewed_at`, and `annotation_origin`. The origin is `independent`, `adjudicated`, or `machine_assisted`. The annotation digest uses the entire original JSON object and `json_sha256`. Privacy clearance and independent agreement have separate evidence.

`build_candidate_targets` rejects stale input hashes, invalid offsets, duplicate candidate pairs, and mixed generator versions. With a matching review, `target=1` requires exact boundaries and the same label as the annotation. All other candidates receive `0`. Diagnostic precedence is `exact`, `wrong_label` at identical boundaries, `boundary` for a same-label overlap at different boundaries, `overlap_other_label`, then `no_overlap`. Without a supplied review, `target` is null and `match_status` is `unverified`. Target rows and annotation-derived fields stay outside model features.

The candidate experiment writes private UTF-8 JSONL predictions. Training and evaluation rows extend the target record with `system`, `score`, `threshold`, and the binary `prediction`. Inference uses candidate keys and rule IDs in place of gold fields and reports every combined model decision. Neither export stores span text. Resolve each row against its document ID, text hash, and half-open offsets. Training and evaluation reports record split and input provenance. Checkpoints and reports record `threshold_source` as `train_group_cv`, `fixed_default`, `validation`, or `development_group_cv`. The training report describes cross-validation in `group_cv`. A prepared source group must map to a single frozen group within each evaluated split. Inference writes `<output>.report.json` with the checkpoint and input hashes, run mode, document count, and prediction row count. Each input notice's `synthetic` flag must match the checkpoint. Commands reject existing outputs.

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

This approval covers the research corpus. The tracker handles notices that students submit, and it can send the prepared text of a public web notice to a provider to [write questions for a student](tracker.md#know-what-the-service-sends). The questions never become annotations or training data. The [paired mail upload route](#redacted-mail-from-paired-computers) uses prepared mail for task extraction under the tracker storage notice. Mail in the corpus still requires the approval above.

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

## Train applicability features

`train-applicability` joins `build-pairs` rows to the reviewed split assignments by `doc_id`. Every pair must belong to `train` or `validation` and to a group without a held-out assignment. Synthetic rows require `--allow-synthetic`. All pair rows either omit `audience_policy` or record `assume_all_students_without_audience`. A mixture stops the run.

`ApplicabilityInput` allows `doc_id`, `event_id`, `profile_id`, `event_text`, `audience_texts`, `condition_texts`, `reference_date`, `source_type`, `cohort`, `degree_level`, `major`, `program`, and `status`. IDs join records and stay out of the feature matrix. Reference date and source come from the prepared notice. In `human` and `predicted` modes, the supplied annotation must contain the matching event. Its linked AUDIENCE and CONDITION spans must resolve to the prepared text. In `none` mode both span lists are null and cue extraction uses `event_text`. Constraint fields, labels, reasons, policy flags, and annotation/profile-set hashes stay outside the model input. The structured features compare profile cohort, major, and program with recognized text cues and omit their raw profile values.

GroupKFold assigns the whole pool to folds for each seed before source and learning-curve filters apply. The filters affect fold training only. A learning curve uses nested seeded samples of training-fold web groups, with the selected group count rounded up. TF-IDF learns word unigrams and bigrams from distinct training events in each fitted fold. The [draft lexicon](../src/modeling/applicability_lexicon.json) supplies the Vietnamese cue forms and requires team review.

`--model lightgbm` is the default. `--model logreg` fits multinomial logistic regression with `lbfgs` and defaults of `C=1.0` and `max_iter=1000`. Both models use the same features, folds, and sample weights. For logistic regression, `MaxAbsScaler` fits on the filtered training rows of each fold and scales only the cue counts, `n_audience`, `n_condition`, `audience_chars`, `cohort_distance`, `n_mentioned`, and `n_required_unknown`. Binary and TF-IDF columns retain their original values. `--params` and `--param-grid` accept parameters for the selected model. The run seed sets `random_state`.

Each run creates a new directory under `reports/generated/applicability/<run_id>/` by default. `--output-dir` supplies an exact new directory path. The run contains the following files.

| File | Contents |
|---|---|
| `record.json` | Run ID and time, model family, configuration, selected parameters, Git and dependency provenance, input and lexicon hashes, annotation/profile-set hashes, audience policy, library versions, per-fold counts, and selected web groups |
| `folds.jsonl` | Seed, group ID, and zero-based held-out fold, shared by all experiments in the run |
| `oof_predictions.jsonl` | Experiment, seed, fold, pair IDs, gold silver label, predicted label, and probabilities keyed by class |
| `metrics.json` | Model family, fold and pooled out-of-fold scores per seed, means and population standard deviations across seeds, both weighting schemes, and a fold-trained majority baseline |
| `feature_names.json`, `importances.json` | Ordered feature names and corresponding LightGBM gain or logistic regression coefficients by experiment, seed, and fold, plus the final fit when requested. Logistic regression fold entries store `coefficients` keyed by observed label, and `final` contains the label-to-coefficient map. |
| `model.txt` or `model.json` | With `--fit-final`, the model fitted on the train/validation pairs from every `--train-sources` value, with all web groups. LightGBM writes `model.txt` and logistic regression writes `model.json`. |
| `tfidf.json` | With `--fit-final`, the final TF-IDF vocabulary and IDF weights. Disabled TF-IDF writes null. |

Logistic regression `model.json` stores `coef` and `intercept` in `classes` order and coefficient columns in `feature_names` order. `scaler.max_abs` maps each scaled feature to its training maximum absolute value. Divide those columns by their recorded maxima, using a divisor of one for zero maxima, then apply softmax to the class scores. A one-class fit predicts its observed class with probability one and exports zero coefficients and intercept. The run record gives the saved model class order.

Out-of-fold probabilities use the order APPLIES, NOT_APPLIES, and UNCLEAR. A class absent from the training rows receives probability zero. Metrics record `label_origin=constraint_rule`. They include three-way macro-F1, per-class precision, recall and F1, confusion matrices, APPLIES recall, and denominators. Event weighting gives each pair the reciprocal of its event's profile count. Slices cover source, events whose silver label varies by profile, and selected rule reasons. Parameter-grid selection uses mean event-weighted out-of-fold macro-F1 on the first experiment. These scores measure agreement with the silver rules within the train/validation pool. The [evaluation protocol](evaluation.md) defines the reserved evaluations.

## Train BamiBERT on the LightGBM reference folds

The local snapshot uses the train and validation partitions of v3.3. The historical label-blind sample selection follows commit [ede0cd3](https://github.com/NgTHung/smartnotice/blob/ede0cd3/src/modeling/decision_reference.py). Group assignment follows commit [df97d90](https://github.com/NgTHung/smartnotice/blob/df97d90/src/modeling/applicability_training.py). The recovery script validates the release hashes and reproduces the sampled 50 profiles for each of 1,873 events and the five held-out folds for seeds 42, 43 and 44. It writes `sample.jsonl`, `profiles.jsonl`, `pairs.jsonl`, `folds.jsonl`, and `record.json`. The sample holds the IDs and silver labels. The full pairs contain prepared text. The record stores hashes and row counts.

BamiBERT starts every fit from the [Qualcomm-AI-Research/BamiBERT checkpoint at revision 57bc1340](https://huggingface.co/Qualcomm-AI-Research/BamiBERT/tree/57bc1340debbe4e348ec549047a763caebe4a977), a Vietnamese encoder distributed under BSD 3-Clause Clear and the Qualcomm Responsible AI License. Keep the local checkpoint in `tmp/bamibert-checkpoint` with `config.json`, `model.safetensors`, `tokenizer.json`, `tokenizer_config.json`, and `special_tokens_map.json`. Training reads local files and verifies the pretrained weights' SHA-256.

The recorded Windows run used Python 3.12.13, PyTorch 2.8.0 with CUDA 12.6, and Transformers 4.57.3. To recreate that runtime, use an isolated uv environment with the CUDA wheel from the [official PyTorch index](https://pytorch.org/get-started/previous-versions/).

~~~powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path (Get-Location).Path 'tmp/ref50-bamibert-venv'
uv sync --locked --extra ml --cache-dir .uv-cache
$bamiPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts/python.exe'
uv pip install --python $bamiPython --cache-dir .uv-cache --index https://download.pytorch.org/whl/cu126 'torch==2.8.0+cu126'
uv pip install --python $bamiPython --cache-dir .uv-cache 'transformers==4.57.3'
~~~

The training script verifies sample, fold, and profile hashes before fitting. Each fit updates the last encoder block and classification head for two epochs with AdamW at learning rate 0.0001, a token limit of 128, and a default batch size of 128. Each fit scores the held-out pairs for its fold. The original test and domain-test splits remain reserved.

The run directory includes a checksummed `plan.json`, per-fold fit and prediction files, the seed-42 fold-0 checkpoint, merged `oof_predictions.jsonl`, and `record.json`. Rerun the command with the same settings and output to resume verified folds. Start a new output for a different configuration or code revision. The scoring tool validates out-of-fold coverage and writes `report_metrics.json`. Pass `--lightgbm` with an aligned replay prediction file to compute paired group bootstrap intervals.

### Freeze the final BamiBERT fit before scoring

`tools/evaluate_bamibert_heldout.py fit` uses the ref50 development sample and the shared `calibration_groups.json`. It excludes all 36 calibration groups and fits on every remaining pair by default. Pass `--pair-cap N` to sample up to N profiles per event and silver label with seed 42. Each epoch records the fit loss, Macro-F1 on the fixed monitor of fit rows, and loss and Macro-F1 on the full calibration groups. It chooses temperature on calibration logits and a raw decision threshold on seed-42 out-of-fold probabilities. The run directory contains weights, `fit.json`, `fit_rows.jsonl`, `risk_coverage.jsonl`, and `final_record.json`.

Commit a copy of `final_record.json` before running the `predict` phase with `--freeze-file`. The phase verifies that the tracked record matches the fitted weights, then reads the frozen `test` and `domain_test` inputs for the single scoring pass. Its `heldout/heldout_predictions.jsonl` contains identifiers, labels and raw probabilities. The reference labels derive from machine-assisted annotations and the applicability rules under the 2026-12-08 team evaluation policy. Keep input text and generated files private. The `latency` phase times requests of 50 profiles on development calibration events using the same frozen model.

## Separate evaluation groups

Source threads and manually assigned template groups merge with exact/near text duplicates. Similarity uses normalized character sequences with the threshold passed to `split`; transitive matches form one group. The seeded allocator targets 70/15/15 (train/validation/test) by document count but cannot guarantee exact proportions or nonempty small splits.

Any group containing a reserved web notice is removed from the ordinary pool. Its web documents receive `domain_test`; related email receives `excluded`. The `split` command writes `doc_id`, `group_id`, `split`, `text_sha256`, `seed` and `similarity`. The hash binds each assignment to the exact UTF-8 prepared text. Candidate training and the development audit reject a missing or mismatched text hash. Rows with the same `text_sha256` must share one frozen group, including inside train, so duplicates cannot cross grouped folds. This check uses assignment metadata. When regenerating legacy assignments, use the original notices and grouping settings and verify that split membership agrees with the frozen record. Candidate readers also accept imported snapshots that omit grouping settings. Persist assignments and review group merges before training. Synthetic flags travel with every notice and derived pair.

`allocate_frozen_groups` in `src/preprocessing/frozen_split.py` balances whole groups using supplied nonnegative feature counts. It returns document IDs, current group IDs, split names and prepared-text SHA-256 hashes. Previous assignments pin existing documents and new members of their groups to their original split. Missing old documents, changed bound text, incompatible reserved assignments and merges across frozen splits fail validation. Group IDs can change as membership grows; document IDs and split names remain the join keys for preserving assignments.

`tools/freeze_curated_split.py` accepts a curated snapshot with `notices.jsonl`, `annotations.jsonl`, `checksums.json` and `human_review.json`. It verifies the notice and annotation file hashes against the review record and validates annotation offsets and links. A first release reserves about 45 web documents across source sites before allocating the ordinary pool. It uses similarity 0.8 by default, balances source, span counts, CONDITION presence and audience categories, and selects a seed using count balance alone. `record.json` records parameters, source/code/lock hashes, counts and review limitations; `assignments.jsonl` also binds each row to the notice-file hash. A supplied `--group-map` requires a companion `.record.json` binding its hash, notice-file hash and similarity threshold.

To extend a release, pass `--previous` with the old release directory and a newly reviewed cumulative input snapshot. The grouping threshold must match. The ordinary `split` CLI command does not preserve previous assignments. Test and domain-test directories from the freeze utility contain unlabeled tasks and incomplete gold-review queues; historical assisted annotations are retained separately as reference. These held-out sets become gold only after independent double annotation and adjudication. The utility records group review as incomplete; an allocation freeze does not establish human acceptance of duplicate groups.

### Optional BamiBERT web imports

Select `Dùng BamiBERT` in `Thêm thông báo` for public or invented web text, or in
`Thông báo từ trường` for a public school page. The `Từ email` tab of `Thêm` always
uses BamiBERT when a host is configured. For `POST /v1/notices`, set the strict boolean
`use_bamibert` to `true`. Omitting the flag or passing `false` uses the local
extractor, as do background polling and synthetic demo feeds.

A `kind: "email"` request carries the raw MIME bytes of one mail in base64. The service
redacts the mail in memory before extraction and keeps only the prepared text. Omit
`stream` to let the service derive one from the bytes, so the same mail is added once.
Set `consent_ref` to a reference for the sender's consent. The service checks that it is
present and does not store it.

```json
{
  "kind": "web",
  "stream": "sample",
  "text": "Sinh viên nộp hồ sơ học bổng trước ngày 25/12/2026.",
  "reference_date": "2026-12-01",
  "use_bamibert": true
}
```

For a URL request, replace the stream, text and reference date with a `url` from
an enabled school source. The service reads and redacts the page. An unverified
publication date on the page leaves the reference date unset.

Automated URL submissions set `worker_only: true` together with `use_bamibert: true`.
The service then asks only the team worker and returns `model_unavailable` instead of
falling back to the Space. `worker_only` without `use_bamibert` returns `invalid_input`.

The service sends only the redacted text and optional reference date to either
host. The board sets `bamibert_available` when either host is configured.
`bamibert_hosts` lists the configured hosts in the order of the calls: `worker` for
the team computer and `space` for the Hugging Face Space. `bamibert_text_limit` is
the longest redacted text that such an import accepts, 16,000 characters with the
worker and 12,000 with only the Space, or `null` without a host. Both dashboard forms
use these fields to name the recipients before the user submits a notice.
The [worker setup](tracker.md#run-the-bamibert-worker) lists the required settings.

The worker on a team computer accepts up to 16,000 characters. The service calls
it first when configured. The connection timeout is 3 seconds. The service
allows 30 seconds from the start of the request to receive the complete response.
If the worker cannot acquire its inference lock within 10 seconds, it returns
HTTP 503. A transport failure, an unsuccessful HTTP response, a response body
over 16 MiB or a malformed response envelope allows fallback to the configured
Hugging Face Space when the text fits its 12,000-character limit. With only the Space configured, longer text returns
`invalid_input`. If the configured worker is unavailable and there is no eligible
fallback, or if both hosts fail, the service returns retryable HTTP 503
`model_unavailable`. A valid empty event list returns `no_events`. Invalid event
evidence returns HTTP 502 `model_invalid_output`. Both results end the request
without another host call. Each event supplies an argument list. Each `TIME`
argument supplies the ISO date or `null` and the boolean `inferred_year` derived
from its exact span text and the notice's reference date. The tracker reads the date
from the span text itself and uses only its own result. An answer that states another
date for the same text is rejected. If only one side reads a date, the hosts run
different versions of the normalizer, and the answer stays valid.

The normalizer accepts one date per span, in digits or as `ngày 25 tháng 12 năm 2026`.
For `dd/mm/yy`, years 00–49 denote 2000–2049 and set `inferred_year` to false.
Years 50–99 stay unresolved. The normalizer can ignore a leading column marker
such as `Cột 1: ` or `1: ` and a trailing empty marker such as `; Cột 2:`.
It preserves the original span and offsets.
Cues such as `trước` and `đến hết`, a clock time or range, a weekday, a part of the day
and Markdown emphasis can surround it. Intervals, several dates, durations and other
wording stay unresolved.

The Space refuses a notice when the number of predicted actions multiplied by the
number of token windows exceeds 256. It can also refuse a request when its ZeroGPU
run limit is reached. The number of allowed runs is unspecified in the ZeroGPU
documentation. These refusals return `model_unavailable`. The Space hit its run
limit after a few calls with invented notices during the
[recorded validation](../reports/validation-2027-01-01-inference-worker.md).
That check compares outputs and measures runtime on invented notices.

Local and remote imports have independent concurrency limits. Only Space calls
count toward the rolling hourly quota of 12 per service process, 4 per client
and 8 across all demos. Clients share a key by IPv4 address or IPv6 /64. Failed
Space calls count. A demo that reaches either host consumes one submission from
the general demo limit, even when the worker falls back to the Space. An identical
successful import can be replayed without another extraction. A quota refusal
returns HTTP 429 with `Retry-After`. A service restart resets these counters.

Both hosts return event payloads. The tracker builds the annotation and assigns
`annotator_id="bamibert-space"` for either host. The task shows this value in
`extractor`. The shared identifier prevents a change of host from triggering
the tracker rules for a change of extractor. The service logs which host
answered. Both hosts keep notice text out of their logs. The task list
includes the status and date review flags. Fetch full evidence and history from
`GET /v1/events/{event_id}`.

Switching extractors on the same document and reference date records `reextracted`
for matched tasks and keeps user corrections and context from prior notices. A document superseded for a task cannot
replace its newer revision by changing extractors. Newly detected actions create tasks.
When a live school page returns to an earlier version, the tracker applies the
current page as a revision even if the extractor changed. The action offsets saved
for that version then identify a task whose action the new reading states with a
shorter or longer span, under the same rule of one unambiguous match. Historical
pasted text follows the replay rules. An omitted action alone keeps its existing task.
When switching on the same document, one unambiguous nested action span can match
an existing task in either direction. Exact matches take precedence. Later notices
in the same stream can use either matched wording to revise that task. If a later
notice lists both actions separately, the tracker drops the inferred match.
Saved workspaces keep these matches in `wording_aliases` and explicit merges in
`aliases`. An unrelated notice or an ignored older notice in the same stream
does not prevent switching extractors on a task's current page.
A page that repeats a task unchanged updates the action offsets used for matching
without adding a task version. Saved workspaces keep these offsets in
`confirmed_actions`, keyed by task ID with the stream, document ID and action spans.
Older workspaces without this field use the versioned task evidence.
The workspace also stores `page_actions` with task IDs and half-open action offsets
per stream, document and reference date. When switching on an older page, a shorter
or longer span inside or around a superseded action cannot create a duplicate.
Snapshots saved before this index existed use the change history to identify tasks
that the page supplied. They recover import order from the saved sequence of seen notices. They lack historical offsets for nested matches.
Switching extractors still runs when every known task on the page has moved on.
A newly detected action can revise an existing task from another page subject
to the reference-date check. When either publication date is missing or the dates
match, the page first imported later takes precedence. Switching extractors does
not change this order. After deletion the page retains only the removed action's
offsets to block the same wording on replay. Distinct shorter actions inside a
removed composite action can still be extracted. Merging an older notice leaves the current page's
action offsets intact.
Switching can add a `date_added`
alert or signal a moved date, removed date or changed school status.
A switch preserves both a corrected date and the prior school date used for
comparison, even if the other extractor suggests a different date.
`date_baselines` keeps each extractor's reading separately from the first import,
even before a user edits a field. A date carried over from a cancellation that
states no date is not a new reading. The tracker preserves both the correction
and the existing readings. A disputed field waits for an unambiguous reading.
A missing reading counts as a value. Repeating the same reading after a switch
keeps the correction. A later change in that extractor's reading can replace it.
When a revised page changes a date, the tracker discards earlier readings for
that field. Switching extractors on the same page keeps both readings.
For example, if the local extractor reads 20 December and BamiBERT reads
25 December, a correction to 24 December survives either repeated reading.
A later BamiBERT reading of 28 December updates the task and raises
`edit_overridden`. Older snapshots without this field start with the stored source date.
Automated web submissions can set `preserve_extractor: true` to skip a notice
already processed by the other extractor. The default is false for manual imports.

[Fixed rules](../src/app/schedule_tables.py) read schedule tables in the text of a
BamiBERT import, including mail. They replace the model's events in each row they can read.
A schedule table has the header line that `parse_html` prints for a table without `th`, with
one `Từ`, one `Đến` and one `Nội dung` column, such as
`Cột 1: Từ 9h ngày; Cột 2: Đến 21h ngày; Cột 3: Khóa; Cột 4: Nội dung thực hiện`.
Each row becomes one event with a `START`, a `DEADLINE` and its `Khóa`, `Khoa`, `Ngành`,
`Đối tượng` or `Sinh viên` cells as `AUDIENCE`. A cell such as `Tất cả` restricts nobody
and is left out. The header line joins the evidence because it can state the clock times.
Offsets refer to the prepared text, which the rules leave unchanged. The event keeps
details that the model linked to the row's action, except dates. An audience that the
model found outside the table applies to all its rows. The annotation keeps the
identifier `bamibert-space`.
The model's events remain for a row with a different number of cells than the header,
an empty action or date cell, no readable date, a deadline before the start or a cell
that crosses a sentence boundary.

Rows that repeat an action for different audiences are separate tasks. Spellings of one
cohort, such as `K25` and `Khóa 2025`, name the same task. Any other change to the
audience of such a row creates a new task, and the earlier task stays. A task saved
without a row audience continues as the first of these rows. Other repeated actions
share one task, including rows that state different dates for the same audience.
Identical arguments are deduplicated. When one
time span has competing roles in a task, each affected field requires review. The
worker returns such a span once per role. The Space leaves it out, so after a fallback
the date is missing without a review flag, and a task that had it shows a `removed` alert. For each role, matching dates count once. Conflicting
dates retain prior values if available and set `extraction_review`. The `review_dates`
list names the affected fields. An explicit date in PATCH confirms that field. Choose **Xác nhận ngày** in the task details to confirm the displayed date or a new value. For a disputed date, explicitly sending JSON
`null` for the field confirms that no date applies. The dashboard offers this
choice separately for each disputed field. A blank input alone sends no change.
A null date outside the disputed fields returns 422. A status-only edit leaves
date conflicts open.
An omitted field keeps its review flag until confirmation or a clear replacement.
A carried school status does not copy a quotation from another document.
If only another part of the page changes, confirmed dates and status remain
settled. The tracker still checks checklist quotes against the new page and
marks the checklist outdated if a quote disappears.

BamiBERT does not determine school status. The tracker keeps the last known status
or uses `unknown` for new tasks. Calendar exports mark unknown or postponed tasks
and tasks awaiting status or date review as `TENTATIVE`. Cancelled tasks remain
`CANCELLED`. Cancellation and postponement cues outside annotated spans set `status_review` without changing status or reassigning time roles.
The fields `cancellation_cue` and `postponement_cue` record cues outside annotated
spans. The remote extractor checks each event's evidence and sentences linked to
no event. A warning in an unlinked sentence prompts review for every event on the
page because the responsible event is uncertain.
A cancellation cue without a date keeps prior dates, including during a merge.
When switching extractors, a missing date for a corrected field preserves the
school's earlier date for comparison with later notices. A new date after postponement
or cancellation also needs a status check, even when the dates conflict. To record the school's verified status, POST the
current `version`, `confirm_status_review: true` and `verified_status` to
`/v1/events/{event_id}/seen`. Choose `scheduled`, `postponed` or `cancelled`.
Sending a verdict without explicit confirmation returns 422. Sending one when
there is no pending status review returns 409. A task with `status_verified`
keeps the user's verdict when switching extractors or repeating the same evidence.
Across extractors, the tracker compares the task's evidence text because the two
extractors may return different spans. A change elsewhere on the page alone does
not reverse a verified cancellation. The tracker stores SHA-256 hashes of prepared
sentences with cancellation or postponement cues in `status_cue_hashes`. A new
cue sentence reopens review of a previously verified schedule and makes the
calendar entry tentative. A change in unrelated text alone does not reopen it.
The calendar exports a verified cancellation as `CANCELLED` and a postponement as
`TENTATIVE`. An older client that acknowledges a cancellation or postponement cue
without specifying the result leaves a previously scheduled event unconfirmed.
Clearing an active status warning adds an `edited` change and increments the task
version used as the calendar sequence. Change summaries include `status_review`.
Repeating the same evidence after a change elsewhere on the page keeps the
confirmed status and dates. Opening the task alone only clears ordinary alerts.
Eligibility decisions use the configured predictor.

### Redacted mail from paired computers

| Route | Credential | Request and success response |
|---|---|---|
| `POST /v1/agents/pairing-codes` | Account login token | 201 with `code` and `expires_in: 600`. Replaces the workspace's unused code. The workspace must have accepted `TERMS_VERSION` 2 and have fewer than five computers. |
| `POST /v1/agents` | One-use code | Accepts `code` and `name`. Case, whitespace and hyphens in the code are ignored when matching. The request accepts code strings up to 20 characters and names of 1 to 40 characters without control characters. Returns 201 with `token` once. |
| `GET /v1/agents` | Account login token | 200 with paired computers, oldest pairing first. Each has `id`, `name`, UTC `paired` and nullable UTC `last_upload`. |
| `DELETE /v1/agents/{id}` | Account login token | 204 on revocation, or 404 `not_found` when the ID is absent or belongs to another account. |
| `GET /v1/agent/status` | Agent bearer token | 200 with `name` and `deletes_on`. The date is in UTC and is null if expiry is more than 30 days away. |
| `POST /v1/agent/notices` | Agent bearer token | Accepts one `MailUpload` and requires current storage terms. Returns 200 with the integer `changed`, including zero for a duplicate. |

The exchange route counts up to 100 attempts per client address in a 15-minute
window, including successful attempts. IPv6 uses one counter per /64. The route
returns 401 `invalid_credentials` for a wrong, used or expired code and 429
`too_many_attempts` after the address limit. A full workspace gets 409 `conflict`
when it requests a code. A code request without a workspace returns 409
`workspace_required`. A code request or upload with outdated terms returns 409
`terms_outdated`. The status and upload routes return 401 `agent_revoked`
for an invalid or revoked agent token. The upload route returns 409
`agent_outdated` for a filter version below 4. Uploads with current terms and
filter version count toward a rolling limit of 120 per account per hour, shared
by its paired computers. The limit applies before the second privacy pass and
extraction. HTTP 429 `rate_limited` includes `Retry-After` in seconds. Restarting
the service clears the limit. See the [tracker error table](tracker.md#handle-errors).

`MailUpload` accepts only the following fields.

| Field | Contract |
|---|---|
| `text` | Prepared text of 1 to 16,000 Unicode code points. |
| `notice_title` | Optional redacted subject of up to 512 characters. The agent omits it unless `SMARTNOTICE_SEND_MAIL_TITLE=1` is set. |
| `redaction_count` | Nonnegative integer count reported by the agent's filter. |
| `reference_date` | ISO date from the message header, or null. |
| `stream` | 1 to 64 lowercase ASCII letters, digits, underscores or hyphens. The agent uses the first 32 hex digits of a keyed digest of the thread root, or of the message bytes if the root is missing. |
| `parser_warnings` | Up to 20 codes. Each matches `^[a-z_]{1,64}(:[A-Z][A-Za-z0-9]{1,63})?$`. |
| `filter_version` | Integer version of the agent's privacy filter. |

The tracker applies a second privacy filter, adds its replacements to the
reported count, and hashes the received UTF-8 text. Task offsets refer to the
service-prepared text. `privacy_review_required` stays true. New notices go
through the configured BamiBERT providers using the same request and fallback
rules as [web imports](#optional-bamibert-web-imports). The service checks the
pairing before each provider request, including fallback and result retrieval
from the Space. A snapshot changes only while the account and pairing remain
active in the transaction that saves it.

Account database schema 3 adds `agents` and `pairing_codes`. The tables store
SHA-256 hashes of the agent tokens and codes. The computer ID, name, pairing
and upload times, and code expiry are stored as readable metadata. Opening a
version 1 or 2 account database upgrades it to version 3. Deleting or expiring
a workspace cascades to its pairings and unused code. A password reset or
account disable clears both as well. Agent requests do not extend workspace
retention. `last_upload` records when the request passed the pairing, terms and
filter checks, the hourly limit and the concurrent-import check. It precedes
extraction and duplicate detection.

The agent's local state records the mail connector, target folder or label,
start date, random `connection_id` and hashes of finished messages. The optional
`confirmed` field stores the SHA-256 of the UTF-8 service address, bearer token
and connection ID, separated by zero bytes, after the student confirms the upload.
With subject sharing enabled, the digest input ends with another zero byte and
the UTF-8 string `notice_title`. Changing this setting requires confirmation.
The tracker stores the redacted subject or school article title as optional
`notice_title` on each task and returns it in list and detail responses.
Missing titles leave the inbox to summarize the actions. Titles stay outside
the extraction text and its offsets.
A missing digest requires confirmation. The Gmail credential includes the
connection ID. Missing or mismatched IDs require disconnecting and reconnecting
before preview or upload. Disconnect removes the matching credential and clears
the local state under an operating system lock. The service address and token
stay in the credential store.

When two computers upload mail with the same received-text hash and reference
date, the duplicate is skipped. If the second stream has no committed notice,
the workspace links it to the stream that supplied the match. Later uploads use
the matching stream for duplicate checks and task revisions. A stream with its
own committed notices keeps its task history. The workspace saves up to 2,000 links in
`stream_links` and drops the oldest first. Older snapshots load without links.
