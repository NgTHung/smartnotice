# Requirement checklist design, 2026-12-30

A student reading a school notice often cannot tell whether it applies to them, because the notice asks for things their SmartNotice profile does not hold: a faculty, a class, a number of credits, a grade average. The tracker answers with one broad question that quotes the text and leaves the student to interpret it. This design uses a hosted language model to split that text into short questions, then lets code work out the result from the student's answers. It is for the contributor who builds the change and the frontend owner who displays it.

This is a dated plan. It extends the [applicability questions design](2026-12-25-applicability-questions-design.md). The [tracker guide](../../tracker.md) describes what the code does.

## Set the goals

- Treat mail as addressed to its reader, so it applies unless the model says that it does not, and it needs no question.
- Turn each requirement of an unclear web notice into a yes-or-no question with an exact quote.
- Skip what the profile already answers, and show the student that it was skipped.
- Let code decide from the answers. The language model never sees the profile or the answers and never returns a label.
- Keep the existing question whenever the checklist is unavailable or fails its checks.

The following are outside this change:

- mail, which stays on the service machine
- reusing an answer in another notice
- free-text answers or a chat
- new profile fields, and any retraining of LightGBM
- the extraction model

The change fails, even if it runs, when mail or profile data reaches the provider, when a quote is not in the notice, when a checklist sets a label before the student has answered, or when an answer outlives the wording it was given for.

## Record the evidence

Counted on 2026-12-30 over the 150 web notices in the train and validation parts of `split_65_15_20_v3_3_2026-11-15`. The annotations and constraints are machine-assisted with one reviewer, so the counts describe the corpus and are not a measure of quality.

| Web tasks | Count |
|---|---:|
| All | 589 |
| With a condition, or an audience requirement that the profile cannot hold | 382 |
| With two or more conditions | 101 |
| With neither an audience nor a condition | 74 |

## Compare the approaches

| Approach | Advantage | Cost |
|---|---|---|
| The model writes a checklist and code decides | The provider sees public text only, one result serves every student, and each step can be checked | The model can miss a requirement or confuse "and" with "or" |
| The model compares the notice with the profile and chats | Handles free-text answers | Student data leaves the service, every student and task needs a call, and the model can guess |
| More fixed profile fields | Predictable, no provider | Some requirements are always missing, and LightGBM needs new labels to use the fields |

The project owner chose the first approach on 2026-12-30, with a hosted OpenAI-compatible API from Featherless. The same day the owner decided that unclear mail applies to its recipient, that mail keeps a `NOT_APPLIES` of the model, and that web notices are public, so their whole prepared text may be sent.

## Choose what may be sent

A task qualifies when all of these hold:

1. Its decision is `UNCLEAR` and its pending question is `applies`. Missing profile fields are asked first, as they are today.
2. It states an audience or a condition.
3. Every notice behind it, including those in `basis`, came from the web. A merged task that keeps details from mail does not qualify.
4. The user is logged in. Demos keep the existing question, so that visitors cannot spend the provider budget.

A web notice is a school page that the server read or text that the student pasted as a web notice. The server cannot tell whether pasted text is really public. The form for adding a notice therefore says that web text can go to an AI service and that private mail does not belong there. A new `source` field on each `basis` entry records where that notice came from. It is empty in saved workspaces from before this change, and an empty value does not qualify.

A request holds the prepared text of those notices, their reference dates, and the action, audience and condition of the task. The text has already passed the privacy filter and the check that rejects student lists. The request contains no profile, answer, account name or workspace ID.

[The data contract](../../interface.md) requires a recorded human approval before a real corpus notice goes to a provider. Nobody can review each page while a student waits. This design adds an exception for web notices in the tracker. The corpus rule stays as it is. Approving this document approves that exception.

## Ask for the checklist

The dashboard requests the checklist when the student opens a qualifying task, and shows the existing question while it waits. Importing a notice does not become slower, and tasks that nobody opens cost nothing.

The model returns JSON:

```json
{
  "items": [
    {"id": "a", "quote": "sinh viên Khoa CNTT", "question": "Bạn thuộc Khoa CNTT?", "expects": "yes", "profile": null},
    {"id": "b", "quote": "khóa 2022 trở về sau", "question": "Bạn nhập học từ năm 2022?", "expects": "yes", "profile": {"cohort_min": 2022}},
    {"id": "c", "quote": "không bị kỷ luật", "question": "Bạn có đang bị kỷ luật không?", "expects": "no", "profile": null}
  ],
  "routes": [["a", "b", "c"]]
}
```

- `expects` is the answer that meets the requirement, so an exclusion can be asked without a double negative.
- `routes` lists the ways to qualify. All items of one route are needed, and one complete route is enough. A notice for "sinh viên khóa 2022 hoặc học viên cao học" has two routes.
- `profile` is set only when the quote is entirely about one of the five profile fields. It uses the inclusion and exclusion fields of `AudienceConstraint`.

Reject the whole result when any check fails:

| Check | Reason |
|---|---|
| The JSON matches the schema, with 1 to 12 items and 1 to 6 routes | A longer form would not be answered |
| Every quote is an exact substring of a notice that was sent | Keeps each question traceable |
| Every item is in a route, and every route names known items | Prevents a question without effect |
| Each audience and condition span of the task overlaps a quote | Catches requirements that the model skipped |
| `profile` codes exist in the lexicon and name one field | Prevents a comparison that can never match |
| A question has at most 200 characters, one line and no link | The page text is untrusted and could steer the model |

The checks cannot find a requirement that both the extractor and the model missed, or a wrong route. The form therefore shows the full audience and condition text above the questions.

Accept JSON with or without a Markdown code fence. Retry once when a check fails, then report `model_invalid_output`.

## Decide from the answers

```text
Đối tượng: "sinh viên Khoa CNTT, khóa 2022 trở về sau, không bị kỷ luật"

Bạn nhập học từ năm 2022?         Có, theo hồ sơ   [Đổi]
Bạn thuộc Khoa CNTT?              (Có) (Không) (Chưa chắc)
Bạn có đang bị kỷ luật không?     (Có) (Không) (Chưa chắc)

[Xem kết quả]   [Trả lời chung cho việc này]
Câu hỏi do AI soạn từ thông báo công khai. Hồ sơ và câu trả lời không được gửi đi.
```

With several routes, the form groups the questions under "Bạn cần đáp ứng một trong các nhóm sau" and asks a shared item once.

Each item is met, unmet or open. The student's answer comes first, then the profile when the item has `profile` and the field is filled. `unsure` and a missing answer are open.

| Routes | Label |
|---|---|
| At least one has every item met | `APPLIES` |
| Each has an unmet item | `NOT_APPLIES` |
| Anything else | `UNCLEAR` |

The checklist counts only after the student submits it, even when the profile answers every item. The decision table then becomes:

1. A direct `yes` or `no` to the whole task, with provider `student`.
2. A submitted checklist that gives `APPLIES` or `NOT_APPLIES`, with provider `student-checklist`.
3. Mail that names no audience, or that the model finds `UNCLEAR`, which gives `APPLIES` with provider `mail-recipient`. This replaces the narrower mail rule of the earlier design. `prediction` keeps the unclear result of the model, and the student can still answer `no`.
4. The existing model rows.

`prediction` keeps the automatic decision in cases 1 and 2. The task says "Theo câu trả lời của bạn" and lists the answers. The student can change them, or answer for the whole task instead. A profile change recalculates the items that the profile answers.

When a notice revises the task:

- If the audience and condition are unchanged under the existing comparison, and every quote is still in the current notices of the task, keep the checklist and answers.
- Otherwise drop the checklist. When a new one arrives, carry over an answer only to an item with the same quote, question and `expects`. Ask the student to submit again.

After a merge, the target task's checklist follows the same rule and the folded task's checklist is dropped.

## Change the contract

| Record or route | Change |
|---|---|
| `Basis` | Add `source`, empty by default |
| `Evidence` | Add `checklist`, optional: ID, items with offsets and `doc_id`, routes, answers, submitted flag, model and prompt version |
| `TaskDetail` | Add `checklist_available` |
| `POST /v1/events/{event_id}/checklist` | Takes `version`. Returns the task with a stored, cached or new checklist |
| `PUT /v1/events/{event_id}/checklist` | Takes `version`, the checklist ID and the answers. Returns the board and records `reassessed` |

A task that does not qualify, a changed version or an old checklist ID returns 409. New fields have defaults, so saved workspaces load. Storing a checklist does not raise the task version, but submitting answers does. Answers are saved in the encrypted workspace, and the storage notice already lists them.

## Call the provider

| Setting | Meaning |
|---|---|
| `SMARTNOTICE_CHECKLIST_MODEL` | Model ID. The feature is off when it is empty |
| `SMARTNOTICE_CHECKLIST_KEY` | API key. The service refuses to start with a model and no key |
| `SMARTNOTICE_CHECKLIST_URL` | Base URL, `https://api.featherless.ai/v1` by default. Only HTTPS is accepted |
| `SMARTNOTICE_CHECKLIST_DAILY` | New provider calls in a day, 200 by default |

- Send temperature 0 to `/chat/completions` with a 45-second limit and at most two calls at once.
- Allow 20 new checklists an hour for each account.
- Release the workspace lock during the call. Check the version again before storing the result.
- Keep up to 500 accepted results in memory, keyed by the hash of the request, model and prompt version. Students with the same task share one result.
- Log the error type and status only. Never log the text, the response or the key.

The [Featherless documentation](https://featherless.ai/docs/api-overview-and-common-options), read on 2026-12-30, affects the build and the choice of plan:

- The [completions page](https://featherless.ai/docs/completions) does not list `response_format`. The prompt asks for JSON and the service validates it.
- A [cold model answers 400 and too many calls answer 429](https://featherless.ai/docs/api-reference-error-codes). Both become `model_unavailable`, with `Retry-After` when the provider sends one.
- The [plans page](https://featherless.ai/docs/plans) describes the Chat plan as personal interactive use and Pay-As-You-Go as the plan for application backends. A deployed service needs the second.
- The [logging page](https://featherless.ai/docs/privacy-and-logging) says that API prompts and completions are not logged or stored. The terms of service and data agreement were not read. Read them before deployment.

## Place the code

| Owner | Change |
|---|---|
| `src/app/checklist.py` (new) | Prompt, response schema, checks, result from answers, cache and limits |
| `src/labeling/providers.py` | Move the OpenAI-compatible request into one function that `generate_draft` and the checklist share |
| `src/app/contracts.py`, `src/app/api.py`, `src/app/settings.py` | Contract, routes and settings above |
| `src/app/timeline.py`, `src/app/decisions.py` | The `source` of each `basis` entry, storing, keeping and dropping a checklist, decision order |
| `src/app/static/app.js` | Form, result and "change answers" control |
| `docs/tracker.md`, `docs/interface.md`, `README.md`, `docs/openapi.json` | Behavior, provider exception and settings |

## Test the behavior

Use synthetic notices and a fake HTTP transport:

- each acceptance check, a fenced response and the single retry
- one route, two routes, an exclusion, `unsure`, and a profile answer that the student changes
- unclear mail applies without a question, and mail that the model excludes does not
- no request for mail, a task that keeps details from mail, or a demo
- the request body never contains a profile value or an answer
- answers kept after a date change and dropped after a wording change
- each limit, a cold model, a timeout, and a task that changes during the call
- a saved workspace from before this change

Then measure the real model before turning the feature on for students. Take 40 web tasks with conditions or unsupported requirements from train and validation, never from the test parts. The current approvals for v3.3 do not allow provider use, so a person must first approve those notices for Featherless. A reviewer who has not seen the model output lists the requirements and routes. Report, with counts:

- accepted and rejected checklists
- missed and invented requirements
- wrong `and`/`or` logic
- wrong profile values
- questions the reviewer finds unclear

The team decides from that record whether to turn the feature on. This design sets no target number.

## Know the limits

- The feature has no effect on real pages until an extraction model is connected. The default extractor rejects ordinary prose. #41 connects BamiBERT and is open.
- Forwarded mail and mail to a large list also apply when the model is unsure. The student can answer that such a task does not apply, or cancel or remove it.
- A wrong or missing task from the extractor leads to a wrong checklist or none.
- This branch starts from #46, which is open and builds on #44.
- `feat/frontend` rewrites the dashboard. Its owner needs to add the form.

## Calls made for the builder

These were not discussed with the project owner:

- Pasted web text is treated as public, with a note in the form. A student who pastes private text there sends its redacted form to the provider.
- The model is called for each opened task instead of once for each notice.
- Answers are not reused in other notices. Reuse would need a store of facts that can include grades, hardship or disciplinary status, and a way to tell that two notices ask the same thing.
- Demos never call the provider.
- The limits of 20 an hour, 200 a day, 12 items and 6 routes are starting values.
