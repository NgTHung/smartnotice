# Build and demonstrate the student tracker

The tracker shows how a new notice changes a student's tasks. The default app uses invented Vietnamese notices, a structured text parser and deterministic rules. You can test the integration without training models, accessing a mailbox or sharing research data.

## Demonstrate a revision

Start the app using the [root instructions](../README.md#run-the-student-tracker). Each tab opens a new synthetic session.

1. Select `Đăng ký học phần`. The task has a K24 audience and a deadline of 18 December 2026. Enter `2025` as the admission year. The task moves out of eligibility.
2. Under `Nguồn tin`, select `Mô phỏng nhận tin` next to `Website trường`. The revised notice includes K25 and extends the deadline to 22 December. Compare the highlighted evidence and change history, then open `Lịch` → `Danh sách` and select `Tải .ics` to export an eligible deadline.
3. Use the same control for `Email trường` to see a change in submission channel and deadline. Inspect `Nộp hồ sơ học bổng`. The credit requirement stays unresolved because the profile cannot verify it.
4. Open a task and select `Chỉnh sửa` to correct the date. Use `Danh sách` to complete, cancel or reopen it. Open the avatar and expand `Quản lý phiên` to restart the demo or start empty.

Use `Nguồn tin` → `Nhập thông báo có cấu trúc` → `Văn bản web` for a synthetic example. Submit it again in the same stream with a different date to produce a revision.

```text
Đăng ký hội thảo | K24, K25 | Hạn 26/12/2026 | Moodle
```

The demo accepts one action per prepared sentence with fields separated by pipes. Use a single line per action. The second field gives the audience. A field starting with `Hạn ` gives a deadline, `Nếu ` marks a condition and `Hồ sơ ` marks a document. Other trailing fields are channels. Use `Tất cả sinh viên` for an explicit universal audience. Free-form notices need an extraction model.

## Manage a personal calendar

Use `Thêm` for manual or weekly activities and previews from pasted text or plain UTF-8 email. The browser keeps personal activities, the pasted text for saved activities, preference notes and display edits in tab memory. Reloading or replacing the session clears them. Deadline edits and academic profile changes use the session API. Only the advanced import under `Nguồn tin` sends email bytes to that API, with a consent reference.

Open `Hộp tin` to review uncertain email tasks. The viewer highlights validated spans in prepared text. Source revisions invalidate local edits on the affected tasks. Profile changes can update eligibility without replacing the underlying source.

Run `node --test tests/frontend.test.mjs` with Node.js 24 to check local date boundaries, evidence rendering and email review grouping. The app itself runs directly from FastAPI.

## Divide integration work

| Owner | Entry point | Integration boundary |
|---|---|---|
| A | [Dashboard](../src/app/static/app.js), [API client](../src/app/static/api.js), [calendar export](../src/app/static/calendar.js) | Render `Board`, preserve event versions and show old and new values. FastAPI serves the assets directly. |
| B | [Input preparation and extraction](../src/app/extraction.py) | Provide a packaged callable from `Notice` to `Annotation`. Load model artifacts once when building the service. |
| C | [Timeline](../src/app/timeline.py) | Match actions, record revisions, handle corrections, and return the sorted timeline and change feed. |
| D | [Decisions](../src/app/decisions.py), [mail snapshots](../src/app/watchers.py) | Package the fitted feature transforms with LightGBM, extend questions and connect authorized mail sources. |
| E | [Service](../src/app/api.py), [contracts](../src/app/contracts.py), [web snapshots](../src/app/watchers.py), [Compose](../compose.yaml) | Own API compatibility, the web collector boundary, image build and deployment. |

## Use the API without the dashboard

Open [Swagger UI](http://127.0.0.1:8000/docs). Send `POST /v1/sessions` with `{"demo":true}`. Copy the returned token into Authorize. Other clients send `Authorization: Bearer <token>` on session requests. Keep tokens out of logs, query strings and commits.

| Operation | Behavior |
|---|---|
| `GET /v1/timeline` | Return the profile, current events, ordered changes and remaining demo feeds. Unresolved dates sort last. |
| `POST /v1/notices` | Submit a web text snapshot or base64 MIME bytes with a consent reference. Each input needs a non-identifying stream ID. |
| `POST /v1/watchers/{source}/poll` | Advance the synthetic `web` or `email` feed once. Exhausted feeds leave state unchanged. |
| `GET /v1/changes?after=2` | Return transitions with a session sequence above 2. Use the last received sequence as the next cursor. |
| `PATCH /v1/events/{event_id}` | Send a version with a deadline or status. The source evidence remains intact. |
| `POST /v1/events/{event_id}/answer` | Send the displayed version, field and answer, for example `{"version":1,"field":"cohort","value":2025}`. |
| `PUT /v1/profile` | Replace the whole profile and reassess all events. Send `{}` to clear it. |
| `DELETE /v1/session` | Drop the session, including its profile and history. |

The [OpenAPI file](openapi.json) mirrors [the running schema](http://127.0.0.1:8000/openapi.json). Regenerate it after editing routes or record types. The contract test checks for drift.

```powershell
uv run python tools/export_openapi.py
uv run pytest tests/test_tracker.py tests/test_watchers.py
```

A stream represents one related set of notices. The tracker matches case-folded action text within that stream. A renamed action becomes a new task. Two identical actions in one snapshot cause a conflict. Omission never cancels a task. The same stream, source kind, submitted byte hash and reference date count as a replay, even after a later revision. A genuine return to an identical earlier snapshot therefore requires manual correction. Submit revisions in order.

A changed event replaces its source deadline and retains its open, done or cancelled status. A change elsewhere on the page leaves a manual correction intact. The history holds summaries and source IDs. Only the current task holds the full prepared evidence. Web IDs hash submitted UTF-8 text. Mail IDs hash MIME bytes. Offsets follow the [data contract](interface.md#keep-offsets-stable).

A stale version or a question that is no longer pending returns HTTP 409. Refresh before resubmitting. Invalid input returns 422 without echoing the source. The demo limits each session to 60 tasks, 300 distinct snapshots and 300 transitions. A submitted body must fit in 750,000 bytes and prepared text in 16,000 code points.

## Connect the selected models

Call `create_app(extract=extractor, predict=LightGBMAdapter(score))` at service startup. The default `app` uses `extract_demo` and `demo_decision`. Use the [injected classifier test](../tests/test_tracker.py) for a runnable example with synthetic probabilities.

The extractor receives a normalized, redacted `Notice`. Give the returned annotation an extractor identifier in `annotator_id`. The service validates all span offsets and evidence links before updating the session. The demo timeline accepts one deadline per event. A missing reference year remains unresolved. Inferred years appear in the UI.

The scorer receives one dictionary with event evidence, audience and condition text, source type, reference date, IDs and the five profile attributes. Identifiers support tracing. Exclude them from learned features. The scorer must apply the fitted transforms and return probabilities in `APPLIES`, `NOT_APPLIES`, `UNCLEAR` order. Map the artifact's classes explicitly. Ties abstain. A bare booster lacks the preprocessing pipeline. No model weights ship with this demo.

For `UNCLEAR`, the first question policy recognizes an explicit list such as `K24, K25` and asks for a missing admission year. The answer updates the session profile and runs inference again. It never forces an eligibility label. Unsupported requirements stay available for manual review. Rule outputs and synthetic test scores provide no estimate of model accuracy.

## Poll local sources

Use the session menu on localhost to copy the bearer token. Paste it at the hidden prompt of the [watcher CLI](../tools/watch.py). The CLI submits snapshots to the loopback service only. Select `Làm mới lịch` under `Nguồn tin` to see the results.

```powershell
uv run python tools/watch.py --mail path/to/approved-eml --consent-ref consent-001 --once
uv run python tools/watch.py --url https://example.invalid/notice --selector article --once
```

Replace the illustrative path, consent reference or URL with an approved source. The default parser requires the structured format above. Use synthetic inputs for demonstrations. Remove `--once` to poll every 60 seconds or set `--interval` to at least ten seconds. A failed poll stops the client.

Mail polling reads a flat directory of exported `.eml` files in modification order, up to 525,000 bytes each. The consent reference must cover the entire selection. Use an opaque reference. The watcher hashes thread roots, falling back to the individual message hash. It does not access an inbox provider. The web watcher uses the [collector](../src/collectors/web.py) for robots checks, spacing and size limits, restricts redirects to the original origin and extracts the selected HTML region. The API accepts no arbitrary fetch URLs.

## Run with Docker

```powershell
docker compose up --build
```

The [image](../Dockerfile) runs one Uvicorn process as an unprivileged user. Compose binds localhost port 8000. Check [service health](http://127.0.0.1:8000/health). Run `docker compose down` to stop it.

The process holds at most 64 bearer sessions in memory. The browser requests deletion when leaving the page. Inactive sessions lose access after 30 minutes and a cleanup task runs every 30 seconds. Restarting the service clears all sessions. The CLI can keep a session active. Keep this configuration single-process. Public deployment needs a TLS endpoint, request and resource limits, and a review of logging, privacy and access controls. Automatic redaction leaves human privacy review outstanding.
