# Applicability questions design, 2026-12-25

A student reading a notice on a school website cannot always tell whether it applies to them, and neither can the model. This design runs each extracted task through the LightGBM model selected in the model report and asks the student a question whenever the result is `UNCLEAR`. It is for the contributor who builds the change and the frontend owner who displays it.

This is a dated plan. The [tracker guide](../../tracker.md) describes what the code does, and the [application design](../../system-design-2026-12-22.md) owns the wider application plan.

## Set the goals

- Label every task `APPLIES`, `NOT_APPLIES` or `UNCLEAR` with the report's model and its abstention threshold.
- Ask a question for every open `UNCLEAR` task: a missing profile field when that can settle the task, otherwise a direct confirmation.
- Keep the student's answer separate from the model's result, so the reader can tell who decided.
- Focus on web notices. Mail normally reaches the people it is meant for, so mail without a stated audience needs no question.

The following are outside this change:

- new profile fields such as faculty or class, and any retraining
- free-text answers, which the model cannot read
- correcting a firm model label
- the extraction model, and turning followed school listings into tasks
- the authentication and storage changes in the application design

The change fails, even if it runs, when a student's answer is shown as a model prediction, when a guess replaces `UNCLEAR`, or when an answer outlives the wording it was given for.

## Record the evidence

These figures come from the saved out-of-fold predictions of run `2026-11-26-lightgbm-human-ref50`: seed 42, both sources in training, 18,185 web pairs whose synthetic profile has all five fields. Labels are rule-derived silver labels, and the spans are reviewed annotations rather than extractor output.

| Web pairs with a full profile | Top label | Threshold 0.961 |
|---|---:|---:|
| `UNCLEAR` | 46% | 70% |

Across all 29,450 web pairs, the share of wrong labels among firm ones is 12.9% with the top label and 4.7% with the threshold. The service uses the recorded threshold, 0.9608, which the report rounds to 0.961. The figures here use the rounded value.

Of the 12,816 `UNCLEAR` pairs behind the 70%:

- 18% come from an event without a stated audience.
- 35% carry a requirement that the profile cannot express, such as a faculty or class.
- 35% have a firm top label that falls below the threshold.

These groups overlap. A complete profile therefore leaves many tasks unresolved, which is why a confirmation question is needed. The figures describe synthetic profiles, so they do not predict how often a real student is asked. Errors from an extractor can raise the 4.7%.

## Compare the approaches

| Approach | Advantage | Cost |
|---|---|---|
| Profile question, then confirmation | Every `UNCLEAR` task gets a question the student can answer, without retraining | The same faculty can be asked about again in another notice |
| More profile fields | One answer covers later notices | New labels, retraining and new report results |
| Free-text context | Natural to write | The model reads five fields only, so another model must interpret the text |

The project owner chose the first approach on 2026-12-25, with the mail rule and the 0.961 threshold. Collected answers can later show whether more profile fields are worth the cost.

## Decide each task

Apply the first matching row:

| Case | Label | `provider` |
|---|---|---|
| The student answered `yes` or `no` for this wording | `APPLIES` or `NOT_APPLIES` | `student` |
| Mail without an audience or condition | `APPLIES` | `mail-recipient` |
| Mail without an audience, with a condition | `UNCLEAR` | `mail-recipient` |
| The model's top label is firm and reaches the threshold | That label | `lightgbm` |
| Anything else from the model | `UNCLEAR` | `lightgbm` |

The mail rows follow `build_pairs(..., assume_all_students_without_audience=True)`, including its treatment of conditions. Mail that names an audience goes through the model. The rule assumes that the student received the mail directly. A forwarded message can break that assumption, so the task says that the label comes from the mailbox and not from the text.

When the model abstains below the threshold, `Decision.lean` holds its firm top label for use as a hint. It is empty in every other case.

## Ask the question

An `UNCLEAR` task gets one question at a time:

1. Ask for a profile field when the audience text names a value for it, the profile lacks it, and no known field already conflicts. Check cohort, degree level, major, program and status in that order. Skip the cohort when the text gives only a year of study that cannot be converted without a reference date.
2. Otherwise ask for confirmation. Quote the audience and conditions. If the notice gives neither, say that it names no audience.

```text
Thông báo ghi: "sinh viên Khoa CNTT"
Việc này có áp dụng cho bạn không?
Gợi ý của mô hình: có thể áp dụng
[Có]  [Không]  [Chưa chắc]
```

A profile answer updates the profile and rescores every task, as the cohort question does today. Cohort uses a year input. The other fields use a list of options with Vietnamese labels. Major and program also offer `Khác`, stored as `OTHER`, which matches no named code. A student who prefers not to fill in the profile can confirm that single task instead.

Confirmation has these rules:

- `yes` and `no` decide the task. They take priority over a later model result, for example after a profile change.
- `unsure` keeps the model's result and hides the prompt. The task stays under "To review" while it is `UNCLEAR`.
- The student can change a recorded answer at any time. Choosing `unsure` withdraws a `yes` or `no`.
- A revision keeps the answer when the audience and condition text are unchanged after case and whitespace folding. Otherwise the answer is dropped and the task is assessed again. A date change alone does not trigger a new question, unless it gives a study year such as `năm thứ hai` another meaning.
- After a merge, the target task's answer follows the same rule. The folded task's answer is dropped.

Questions appear on the task and under "To review". Nothing opens as a pop-up.

## Change the contract

| Record | Change |
|---|---|
| `Decision` | Add `lean`, optional |
| `Question` | `field` accepts the five profile fields and `applies`; add `options`, a list of value and label pairs |
| `Answer` | `field` accepts the same names; `value` is validated against the named field, and `applies` takes `yes`, `no` or `unsure` |
| `Evidence` | Add `confirmation`, optional, holding the student's answer |
| `Task` | Add `prediction`, optional, holding the model or mail result behind a student's answer |

`POST /v1/events/{event_id}/answer` keeps its path and version check. It accepts a profile answer only for the field being asked. It accepts `applies` when the task is `UNCLEAR` or already has an answer, and returns 409 otherwise. New fields have defaults, so saved workspaces continue to load. The change history records an answer as `reassessed`. Confirmed tasks reach the calendar through the existing `APPLIES` filter.

## Package the model

No fitted model was saved with the report. Rebuild it with the training command at commit `df97d90`, the recorded inputs and `--fit-final`. A new script, `tools/package_applicability_model.py`, collects the result into one directory:

- the LightGBM text model and the TF-IDF vocabulary with its weights
- the feature names in order and the class order
- a manifest with the threshold from `tau.json`, the lexicon hash, the training commit, library versions and the hash of each file

Before use, score the report's held-out pairs with the packaged model and compare them with the saved seed 42 probabilities. They must agree within 1e-6. This checks the packaging only: it selects nothing and reports no new result.

The vocabulary is derived from participant mail and web text. Keep the directory out of Git, the wheel and the image, and have a person review the vocabulary before sharing it.

`SMARTNOTICE_APPLICABILITY_MODEL` names the directory:

| Setting | Behavior |
|---|---|
| Not set | Demo rules decide, and the task shows `demo-rules` as today |
| Valid directory | LightGBM decides |
| Missing files, wrong hash, or a different lexicon | The service refuses to start |

## Place the code

| Owner | Change |
|---|---|
| `src/modeling/` (new on `main`) | Bring the lexicon, audience cues and feature builder from `df97d90`. Keep cue reading free of numerical libraries, because the demo needs it without the `ml` extra. Add the artifact loader. The training harness stays on its branch. |
| `src/app/decisions.py` | Mail rule, threshold, question choice |
| `src/app/timeline.py` | Record, keep and drop answers |
| `src/app/contracts.py`, `src/app/api.py` | Contract above, model setting, regenerated OpenAPI file |
| `src/app/static/app.js` | Question form, hint, answer and "change answer" control, profile fields |
| `Dockerfile`, `compose.yaml` | Install the `ml` extra and the OpenMP runtime; mount the model read-only |
| `docs/tracker.md`, `AGENTS.md`, `README.md` | Behavior, new package owner, model setting |

Moving the feature code must not change any feature value. The held-out comparison above also checks this.

## Test the behavior

Use synthetic notices and a small synthetic model for automated tests:

- each row of the decision table, including both sides of the threshold
- the question order, a known conflict, an unconvertible year of study, and a second missing field after the first answer
- `yes`, `no`, `unsure`, a changed answer and a stale version
- an answer kept after a date change and dropped after an audience or condition change
- a profile change that rescores other tasks and leaves a confirmed one alone
- a saved workspace from before this change
- each row of the model setting table, and the demo without the `ml` extra

Also check the packaged model against the held-out probabilities, measure container memory against the 512 MB limit, and try the question flow in a browser.

## Know the limits

- `main` extracts tasks from the pipe-delimited demo format only. LightGBM learned from ordinary prose, so its labels on demo text say little about its quality. Useful results on real web notices need the BamiBERT extractor, which is on a separate branch.
- Followed school listings show titles and links without creating tasks. Web notices enter the timeline by pasting or through the watcher until step 4 of the application design.
- `feat/frontend` rewrites the dashboard and handles only the cohort question. Its owner needs to add the option list and confirmation. This change keeps its dashboard edits small to limit conflicts.

## Calls made for the builder

These were not discussed with the project owner:

- Mail with a condition but no audience is asked about rather than assumed to apply.
- `yes` and `no` outrank a later firm model label.
- `OTHER` stands for any major or program outside the lexicon.
- An invalid model directory stops the service instead of falling back to demo rules.
- Work starts from `main` on `feat/applicability-questions`, not from `feat/frontend`.
