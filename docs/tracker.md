# Build and demonstrate the student tracker

The tracker shows how a new notice changes a student's tasks. It keeps one timeline entry per event and follows reschedules, postponements and cancellations as the school revises a notice. The default app uses invented Vietnamese notices, a structured text parser and deterministic rules. You can test the integration without training models, accessing a mailbox or sharing research data.

This guide describes the code in this repository. The [application design](system-design-2026-12-22.md) plans account-owned timelines, a notice queue, school subscriptions and a mail agent. It replaces sessions, workspace keys and the watcher CLI in steps, and each step updates this guide.

## Demonstrate a revision

Start the app using the [root instructions](../README.md#run-the-student-tracker). Each tab opens a new synthetic session.

1. Select `Đăng ký học phần`. The task has a K24 audience and a deadline of 18 December 2026. Enter `2025` as the admission year. The task moves out of eligibility.
2. Select `Web +2`. The revised notice includes K25 and extends the deadline to 22 December. The card shows `Rescheduled` with the old and new dates until you open it and move to another task. Compare the highlighted evidence and the timeline of changes.
3. Select `Web +1`. The school postpones `Nộp hồ sơ học bổng`. The task drops its old date, moves to the end of the list and keeps its audience from the earlier notice. The credit requirement stays unresolved because the profile cannot verify it, so the task asks whether it applies to you.
4. Select `Mail +2` to see a change in submission channel and deadline. Select `Mail +1`. A mail in a new thread mentions `Đánh giá môn học kỳ 1` with an earlier deadline. The tracker asks whether it updates `Đánh giá môn học`. Choose `Merge` to apply it as a revision marked `Moved earlier`.
5. Choose `Edit task` to correct a date, complete, cancel or reopen a task. Use the session menu to restart the demo, start empty or create a calendar link.

Use `Add notice` for a synthetic example. Submit it again in the same stream with a different date to produce a revision.

```text
Đăng ký hội thảo | K24, K25 | Hạn 26/12/2026 | Moodle
Hội thảo AI | K24 | Diễn ra 08/01/2027 | Hội trường A
Hội thảo AI | Tạm hoãn
```

The demo accepts one action per prepared sentence with fields separated by pipes. Use a single line per action. The second field gives the audience. A field starting with `Hạn `, `Bắt đầu ` or `Diễn ra ` gives a `DEADLINE`, `START` or `EVENT_TIME` date. `Nếu ` marks a condition and `Hồ sơ ` marks a document. A field such as `Tạm hoãn`, `Hủy` or `Dời lịch` reports a change of plan and gets no span. `Hoãn sang 15/01/2027`, `Dời lịch: 30/12/2026` or `Gia hạn đến 30/12/2026` gives the new date. Dates use `/`, `-` or `.` between numbers; a dotted date needs its year. Other trailing fields are channels. Use `Tất cả sinh viên` for an explicit universal audience. Free-form notices need an extraction model.

## Divide integration work

| Owner | Entry point | Integration boundary |
|---|---|---|
| A | [Dashboard](../src/app/static/app.js), [API client](../src/app/static/api.js), [calendar export](../src/app/static/calendar.js) | Render `Board`, preserve event versions and show old and new values. FastAPI serves the assets directly. |
| B | [Input preparation and extraction](../src/app/extraction.py) | Provide a packaged callable from `Notice` to `Annotation`. Load model artifacts once when building the service. |
| C | [Timeline](../src/app/timeline.py), [iCalendar output](../src/app/ical.py) | Match actions, record revisions and school status changes, handle corrections and merges, and return the sorted timeline and change feed. |
| D | [Decisions](../src/app/decisions.py), [mail snapshots](../src/app/watchers.py) | Package the fitted feature transforms with LightGBM, extend questions and connect authorized mail sources. |
| E | [Service](../src/app/api.py), [contracts](../src/app/contracts.py), [saved workspaces](../src/app/store.py), [accounts](../src/app/accounts.py), [account database](../src/app/database.py), [web snapshots](../src/app/watchers.py), [school listings](../src/app/web_feed.py), [Compose](../compose.yaml) | Own API compatibility, user authentication, the web collector boundary, image build and deployment. The [application design](system-design-2026-12-22.md#settle-the-team-decisions) records the team decisions. |

## Use the API without the dashboard

Set `SMARTNOTICE_API_REFERENCE=1` before starting the service, then open [Swagger UI](http://127.0.0.1:8000/docs). The page is off by default because it [loads scripts from a CDN](#prepare-a-public-deployment). Send `POST /v1/sessions` with `{"demo":true}`. Copy the returned token into Authorize. Other clients send `Authorization: Bearer <token>` on session requests. To swap an open session for a new one, send its token as `replaces` in `POST /v1/sessions`. The service closes it when the new session opens, and it does not count toward the session limits. Keep tokens out of logs, query strings and commits.

The token identifies a temporary session, not a user. A workspace key reopens a saved workspace for anyone who holds it. By default, any client that can reach the service can create a session without signing in, within the [limits per address](#prepare-a-public-deployment). [Login](#manage-accounts-and-login) can be required.

| Operation | Behavior |
|---|---|
| `POST /v1/auth/login` | Exchange a username and password for a login token. |
| `POST /v1/auth/logout` | End the login sent as the bearer token and the sessions opened with it. |
| `GET /v1/timeline` | Return the profile, current events, ordered changes, remaining demo snapshots and the saved calendar path. Undated events sort last. |
| `POST /v1/notices` | Submit a web text snapshot or base64 MIME bytes with a consent reference. Each of these needs a non-identifying stream ID. Send `{"kind":"url","url":"<address>"}` for a [page of a followed school](#add-a-school-page). |
| `POST /v1/watchers/{source}/poll` | Advance the synthetic `web` or `email` feed once. Exhausted feeds leave state unchanged. |
| `GET /v1/changes?after=2` | Return transitions with a session sequence above 2. Use the last received sequence as the next cursor. |
| `PATCH /v1/events/{event_id}` | Send a version with `due`, `start`, `event_date` or `status`. The source evidence remains intact. |
| `POST /v1/events/{event_id}/seen` | Send the displayed version to clear its change alerts. The version stays the same. |
| `POST /v1/events/{event_id}/merge` | Send `{"version":1,"into":"<event_id>"}` to apply a suggested follow-up to the event it updates. |
| `POST /v1/events/{event_id}/separate` | Send the displayed version to dismiss a merge suggestion. |
| `GET /v1/events/{event_id}/calendar` | Download the event's dates as an `.ics` file. An undated event returns 422. |
| `POST /v1/events/{event_id}/answer` | Send the displayed version, field and answer. `{"version":1,"field":"cohort","value":2025}` fills in the profile, and `{"version":1,"field":"applies","value":"yes"}` decides that task only. See [Ask about unclear tasks](#ask-about-unclear-tasks). |
| `GET /v1/profile-options` | Return the values and Vietnamese labels for each profile field except the admission year. It needs no session. |
| `PUT /v1/profile` | Replace the whole profile and reassess all events. Known major and program names become codes, such as `CNTT`. Send `{}` to clear it. |
| `DELETE /v1/session` | Drop the session. An unsaved workspace loses its profile and history; a saved one stays on the server. |
| `POST /v1/calendar` | Save the workspace and return its calendar path and workspace key. The key appears only once. |
| `POST /v1/calendar/rotate` | Replace the calendar path. The previous URL returns 404. |
| `DELETE /v1/calendar` | Delete the saved copy and its calendar. The open session keeps its data in memory. |
| `GET /calendar/{token}.ics` | Serve the saved calendar to calendar apps without a bearer token. |
| `GET /v1/sources` | List the followed school listings with the result of their last check. Needs no session. |
| `GET /v1/sources/{source_id}/notices` | List the titles, links and dates of one source's notices. Needs no session. |

The [OpenAPI file](openapi.json) mirrors [the running schema](http://127.0.0.1:8000/openapi.json). Regenerate it after editing routes or record types. The contract test checks for drift.

```powershell
uv run python tools/export_openapi.py
uv run pytest tests/test_tracker.py tests/test_watchers.py
```

## Manage accounts and login

Operators create accounts on the machine that runs the service. There is no registration or forgotten-password route, because the service cannot send mail to verify the owner of an account. A user who forgets a password asks the operator for a reset.

Accounts need a data key file, which encrypts what the service stores for them. Create it once, outside the repository and apart from the database:

```powershell
$env:SMARTNOTICE_DATA_KEY_FILE = "$HOME\.smartnotice\data.key"
uv run smartnotice account create-key $env:SMARTNOTICE_DATA_KEY_FILE
```

Set the same variable for the service and the commands below. Without it, the service offers the demo and sessions without a login, and `POST /v1/auth/login` returns `storage_unavailable`. See [Protect stored account data](#protect-stored-account-data) for the backup and for errors at startup.

```powershell
uv run smartnotice account add student-01
uv run smartnotice account list
uv run smartnotice account reset-password student-01
uv run smartnotice account disable student-01
uv run smartnotice account enable student-01
uv run smartnotice account delete student-01
```

`add` and `reset-password` prompt for the password twice without showing it. Scripts can send one UTF-8 line with `--password-stdin`. A username has 3 to 32 characters from `a-z`, `0-9`, `.`, `_` and `-`. Choose names that do not identify a student. A password has 12 to 128 characters.

With Docker, add `compose.accounts.yaml`, which mounts the key file from the path in `SMARTNOTICE_DATA_KEY_FILE`, and run the account commands in the container:

```powershell
docker compose -f compose.yaml -f compose.accounts.yaml up --build -d
docker compose -f compose.yaml -f compose.accounts.yaml exec tracker /app/.venv/bin/smartnotice account add student-01
```

Pass both files to every Compose command. A plain `docker compose up` starts the service without the key, and it then refuses a database that holds accounts.

On a Linux host, the container user 10001 must be able to read the key file: `sudo chown 10001 <key file>`.

Set `SMARTNOTICE_REQUIRE_LOGIN=1` before starting the service to require a login for every new session, including the demo. It needs a data key file. Compose passes the variable to the container. Unset, empty and `0` leave the service open; any other value stops it at startup. The dashboard has no login form, and `tools/watch.py --workspace` sends no login token, so neither can open a session while login is required.

1. Send `POST /v1/auth/login` with `{"username":"student-01","password":"..."}`. The response holds a `token` and `expires_in`, in seconds.
2. Send `POST /v1/sessions` with `Authorization: Bearer <login token>`. Use the session token it returns for all session requests. The two tokens are not interchangeable.
3. Send `POST /v1/auth/logout` with the login token.

A login lasts 12 hours and does not extend with use. Logout ends that login and its sessions. A password reset, `disable`, `enable` or `delete` ends every login of the account. Its sessions fail on their next request and give up their places in the session pool within 30 seconds. One account can hold eight open sessions; a further one returns `busy` until the user closes one. Saved workspaces do not belong to an account: they stay reachable by their key, and calendar URLs never need a login. The [school notice](#show-school-notices) routes stay public too.

After ten failed attempts for one username, the service rejects its logins until 15 minutes after the first of them, even with the right password. Anyone who knows a username can cause this pause.

Each client address can send 100 logins in 15 minutes, right or wrong, before it gets the same `too_many_attempts` answer. This keeps one client from occupying every password check with random usernames. IPv6 addresses count per /64 network, and people behind one router share an address. A login waits up to three seconds for a free check and then returns `busy`. Restarting the service clears both counts.

Behind a proxy, set `FORWARDED_ALLOW_IPS` to the [exact address of the proxy](#prepare-a-public-deployment). Otherwise all visitors share the limit of the proxy's address, and one of them can block every login. Do not use `*`, because clients could then forge their address. These limits do not stop an attacker with many addresses, so a public deployment also needs request limits at its proxy.

### Protect stored account data

Accounts live in a SQLite file at `SMARTNOTICE_DATABASE`, by default `data/tracker/smartnotice.sqlite3`. Each account has a random ID that is never reused. The [schema](../src/app/database.py) links every private row to that ID, so deleting an account deletes its logins, workspace and calendar token, and a later account with the same username inherits nothing.

| Data | Stored form |
|---|---|
| Usernames, creation and login times, disabled states | Readable |
| Passwords | Salted scrypt hashes with N=2^14, r=8 and p=5 from the [OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) |
| Login tokens | SHA-256 hashes |
| Workspace of an account | Encrypted with AES-256-GCM |
| Calendar token of an account | Encrypted, with a SHA-256 hash for lookup |

Each password check uses 16 MiB, and the service runs at most four at a time. Accounts have no expiry; `delete` removes the row. An account workspace ends 180 days after the last login. A running service deletes ended workspaces every 30 seconds, but older database backups still hold them.

**No route uses account workspaces yet.** They are the storage for step 2 of the [application design](system-design-2026-12-22.md#build-in-steps). Until then, [saved workspaces](#subscribe-to-a-calendar) stay in their own unencrypted file.

Keep a backup of the key file apart from the backups of the database. Without the key, nobody can read the encrypted data. To change the key, create a second key file and put its line above the old one in the key file, then restart the service. New values use the first key. Keep the old line while the database or a backup may contain values sealed with it. Copy whole lines: the ID before the colon is derived from the key, so a damaged or mixed line is refused. Save the file as UTF-8. In Windows PowerShell 5.1, `>` writes UTF-16, which the service refuses.

The service refuses to start when the key file is missing or invalid, when it lacks a key that the database uses, or when the database holds accounts but `SMARTNOTICE_DATA_KEY_FILE` is not set. `add`, `reset-password` and `enable` stop for the same reasons. The error lists the IDs of missing keys, and `account list` shows under `data_keys` which accounts need them. Ended workspaces are deleted before the key check, also when it then fails, so they do not need their old key. `list`, `disable` and `delete` need no key, so an operator who lost it can still remove an account. With Docker, the service does not run without the key, so run these commands in a one-off container with the base file only:

```powershell
docker compose run --rm tracker /app/.venv/bin/smartnotice account list
docker compose run --rm tracker /app/.venv/bin/smartnotice account delete student-01
```

The service and the account commands also stop when `SMARTNOTICE_DATABASE` and `SMARTNOTICE_STORE` name the same file.

Disabling an account ends its logins and stops its calendar link. Its workspace stays until retention ends, and `enable` makes the same link work again.

Earlier versions kept accounts in `accounts.sqlite3`. That file is no longer read, and `SMARTNOTICE_DATABASE` refuses it, like any file that this version did not create. Create its accounts again under a new path and delete the old file. The service logs a warning while the old variable `SMARTNOTICE_ACCOUNTS` is set or an `accounts.sqlite3` file is beside the database. A database from a later release is also refused, and the error names its schema version. Run a release that supports it, because a new path starts without its accounts.

## Follow changes to an event

A stream represents one related set of notices. The tracker matches case-folded action text within that stream. Two identical actions in one snapshot cause a conflict. The same stream, source kind, submitted byte hash and reference date count as a replay, even after a later revision. A genuine return to an identical earlier snapshot therefore requires manual correction.

A renamed action or a follow-up in another stream becomes a new task. When its action contains, or closely matches, the action of a task from another stream, the new task carries a `suggestion` and appears under `To review`. Merging applies the follow-up as a revision of the existing task, which keeps its ID, name and user status. Audience, condition and other details that the follow-up kept from its own earlier notices replace those of the existing task, with their evidence. If the follow-up has the same audience and no condition, the existing task keeps its condition. Later notices in either stream then revise the same task. The tracker never merges tasks without the user's confirmation, because similar actions such as `Đăng ký học phần` and `Hủy đăng ký học phần` can be different tasks. It rejects a merge between tasks that share a stream, because one page can list both.

A revision updates the event as follows:

| Situation | Result |
|---|---|
| A `DEADLINE`, `START` or `EVENT_TIME` date moves | The task takes the new date. The change carries the alert `earlier` or `later`; `earlier` wins when dates move both ways. |
| The evidence sentence says `hủy`, `huỷ` or `bãi bỏ` outside annotated spans | `source_status` becomes `cancelled`. If the notice has no date, the event keeps its known dates. The calendar marks the event cancelled. |
| The sentence says `hoãn`, `dừng`, `dời`, `lùi`, `gia hạn` or `thông báo sau` outside annotated spans and gives no date | `source_status` becomes `postponed` and the old dates are dropped. A later dated notice sets it back to `scheduled` with the alert `resumed`. |
| The new date follows a postponement word, as in `Dời đến 30/12/2026` | The event stays `scheduled`. The date moves the only date field the event had, or `event_date` otherwise. `Gia hạn` always moves the deadline. |
| A date disappears without a status word | The field becomes empty, with the alert `removed`. |
| The notice has no audience, channel, condition or document spans | The task keeps its current values. `basis` lists the earlier notices that state them, each with its text, spans and reference date. |
| A follow-up mail gives a channel, condition or document but no audience | The task keeps the earlier audience, and the earlier condition if the mail gives none. They can come from different notices, so `basis` can list more than one. A web page states its full text, so an audience missing there is removed. |
| A follow-up mail repeats the audience but gives no condition | The task keeps the earlier condition with its evidence. A mail with another audience removes it. |
| A notice changes a merged task, repeats its audience and gives no condition | The task keeps a condition that another stream gave, also when the notice is a web page. A web page without the condition removes it when the page gave that condition itself. A merged task saved before version 1.4.0 does not record the stream, so it keeps the condition. |
| The reference date is older than the current version's | The tracker records an `ignored` change with the older values and leaves the task unchanged. Web text without a publication date applies in arrival order. |
| The user corrected a date and the source changes that date | The source date replaces the correction, with the alert `edit_overridden`. A change to other fields leaves the correction intact. |
| Another line on the page changes | The task keeps its version. Omission never cancels a task. |

Alerts collect in `attention` until the user opens the task or sends `seen`. The user's open, done or cancelled status survives every revision. The keyword rules read only the demo-format or extractor-provided evidence sentences; a wording outside these lists leaves the event `scheduled`. Two known limits: `Diễn ra 20/12/2026 | Tạm hoãn` stays `scheduled` because the notice still states a date, and `Hoãn buổi ngày 20/12/2026` reads that date as the old one. Check the highlighted evidence before acting on a status change.

The history holds summaries, evidence sentences and source IDs. Only the current task holds the full prepared evidence. Web IDs hash submitted UTF-8 text. Mail IDs hash MIME bytes. Offsets follow the [data contract](interface.md#keep-offsets-stable).

A workspace imports one notice at a time and rejects others with `busy`, including those from another session opened with the same key. Submit revisions in order and wait for each response before sending the next. The service applies revisions in the order it accepts them. An older mail or dated web notice retried after a newer one is recorded as `ignored`; web text without a publication date replaces the newer revision.

The demo limits each workspace to 60 tasks, 300 distinct snapshots and 300 transitions. A submitted body must fit in 750,000 bytes and prepared text in 16,000 code points.

## Show school notices

The service can follow the [configured university listings](collection.md#follow-listings-in-the-background) and show their latest notices under `School notices` in the dashboard. It follows none by default and then sends no request to any school. Set these variables before starting the service:

| Variable | Default | Meaning |
|---|---|---|
| `SMARTNOTICE_SOURCES` | empty | Comma-separated source IDs: `hcmus-student`, `uit-student`, `ueh-training`, `ueh-student` |
| `SMARTNOTICE_POLL_MINUTES` | `30` | Minutes between checks of one source, from 10 to 1440 |

```powershell
$env:SMARTNOTICE_SOURCES = "uit-student,ueh-student"
uv run uvicorn smartnotice.app.api:app --no-access-log
```

Compose passes both variables to the container. An unknown source or an invalid interval stops the service at startup with the name of the variable.

All sessions share one copy of each notice in memory, so a restart reads the listings again. The first check takes one to three minutes per source because requests are spaced. Notices appear as each page is read. The [collection guide](collection.md#follow-listings-in-the-background) defines the states, failure codes and warnings.

The routes return the redacted title, the original link and dates, but no notice text. `published` is an unverified date from the page. Use `id` and `revision` together to detect a changed title or text. A change to `published`, `date_status`, `warnings` or `removed` alone does not raise `revision`. The dashboard names a `conflict` or `invalid` date next to the notice. These notices reach neither the extraction model nor a timeline on their own, because nobody has reviewed them. The team [agreed](system-design-2026-12-22.md#settle-the-team-decisions) to add that step with an extractor on the service machine and to label the resulting tasks as unreviewed.

### Add a school page

Open `School notices` and enter the address of a notice to read its tasks into the current timeline. The service accepts pages on the site of an enabled source only, and refuses any other address before sending a request. Paste the text of other pages instead.

The page follows the same robots rules, request spacing and [selectors](collection.md#follow-listings-in-the-background) as the background checks. The service derives the stream from the page address, so submitting a changed page again revises its tasks, also when the page returns to an earlier version. Tracking parameters such as `fbclid` and `utm_source` are removed from the address, and equivalent percent-encodings and dot segments count as one address. Addresses with and without a trailing slash count as one page only if its canonical link names one of them. The date on the page is unverified, so a deadline without a year stays unresolved.

The newest copy that a submission or a background check read in the last 10 minutes answers without a request or a wait. Otherwise the submission waits up to 25 seconds for its turn at the site and up to 25 more for the spacing between its own requests, then returns `busy`. When a site asks for a pause or its robots.txt cannot be read, submissions and background checks both wait until the pause ends. `paused_until` in `GET /v1/sources` shows that time.

These limits apply to pages that need a request:

| Limit | Scope | Response above it |
|---|---|---|
| 20 pages an hour | One client address and source | `rate_limited` |
| 60 pages an hour | One source | `rate_limited` |
| 4 pages read or waiting | One source | `busy` |
| 1 page at a time | One workspace | `busy` |

Missing and rejected pages count as well. IPv6 addresses count per /64 network, and people behind one router share an address. Other notices can be added to the workspace while a page is read. If one is being imported when the read ends, the submission returns `busy`, and a retry uses the copy just read.

The redacted text of a submitted page goes to the configured extractor, and no person reviews it first.

The default extractor reads only the pipe-delimited format. An ordinary school page therefore returns `invalid_input` until the service runs with a [selected model](#connect-the-selected-models).

## Subscribe to a calendar

Open the session menu and choose `Save and create link`. The service saves the workspace and returns a calendar URL and a workspace key. Add the URL to a calendar app as a subscription: `Open in calendar app` uses the `webcal:` scheme, and Google Calendar accepts the `https:` URL under "From URL". The app downloads the calendar again on its own schedule, so later reschedules reach it without another import.

The calendar lists events that apply to the profile and that the user has not cancelled. Each date becomes an all-day event. The UID combines the event ID and the date field, and `SEQUENCE` follows the task version, so a calendar replaces an entry after a reschedule. A source cancellation exports `STATUS:CANCELLED` with a `[Hủy]` prefix. A postponed event without dates leaves the calendar. Only action names, dates and status leave the service.

The browser remembers the workspace key and reopens the saved workspace on the next visit. Paste the key into `Open a saved workspace` on another device. The watcher CLI accepts the key with `--workspace` and opens a new session when the previous one expires. Anyone with the calendar URL can read the task names and dates; `New link` disables the old URL. `Stop saving` deletes the saved copy.

Saving is opt-in. The [course proposal](assignment.md) asks that user content and profiles not be stored after a session; an unsaved workspace still follows that rule. A saved workspace keeps prepared, redacted notice text, the change history and the profile in a SQLite file at `SMARTNOTICE_STORE`, by default `data/tracker/workspaces.sqlite3`. The file stores a SHA-256 hash of the key, not the key itself, and no raw MIME bytes or consent references. A saved workspace expires 90 days after its last change or reopened session. Calendar downloads and requests that change nothing do not extend it. The file holds the same text as the session, so automatic redaction leaves human privacy review outstanding.

Calendar apps on another machine, including Google Calendar, need a public HTTPS deployment ([#11](https://github.com/NgTHung/smartnotice/issues/11)). On localhost, a calendar app on the same computer can subscribe to `http://127.0.0.1:8000/calendar/<token>.ics`.

## Handle errors

Every error body holds a stable `code` and a `detail` message for display. Branch on `code`. Messages never quote the submitted notice.

| HTTP | `code` | Client action |
|---|---|---|
| 401 | `session_required` | Start a new session. The previous one closed, expired, lost its login or was lost in a restart. |
| 401 | `login_required` | Log in again, then start a new session. The login is missing, expired or ended. |
| 401 | `invalid_credentials` | Ask for the username and password again. A disabled account gives the same answer. |
| 404 | `not_found` | Refresh the timeline or check the path. A source may not be enabled on this server. A saved workspace or calendar may have expired or been deleted. |
| 405 | `method_not_allowed` | Use a method listed in the OpenAPI file. |
| 409 | `conflict` | Refresh before resubmitting a stale version, answer, merge or snapshot. Split notices with ambiguous actions or deadlines. |
| 409 | `session_full` | Start a new session. |
| 413 | `too_large` | Send a body under the size limit with a `Content-Length` header. |
| 422 | `invalid_input` | Correct the request or the notice format. |
| 422 | `page_rejected` | Show the message. The page is missing, not allowed by robots rules or not a readable student notice. |
| 422 | `no_events` | Tell the reader that no task was found. The input itself was readable. |
| 429 | `rate_limited` | Wait for the `Retry-After` seconds. This network holds or starts too many sessions, or too many pages of one school were submitted, by this network or in total. |
| 429 | `too_many_attempts` | Wait for the `Retry-After` seconds before another login. The username or the client address made too many attempts. |
| 500 | `internal` | Report the failure. The service log holds the exception type and code location. |
| 502 | `model_invalid_output` | Report the model. Its offsets, labels or probabilities break the contract. |
| 502 | `page_unavailable` | Retry later, after the `Retry-After` seconds if given. The school site failed or asked for a pause. |
| 503 | `model_unavailable` | Retry later. |
| 503 | `busy`, or no JSON body | Wait for the `Retry-After` seconds and send the same request. The workspace is importing another notice or reading a page, the account has too many open sessions, the school site is slow, or the extractor, page readers, session pool or login check is full. |
| 503 | `storage_unavailable` | Tell the user that saving failed. Saving is disabled, accounts have no data key, the store is full or the database cannot be written. An open session keeps its data in memory; the next change or a repeated import saves it. |

## Connect the selected models

Call `create_app(extract=extractor, predict=LightGBMAdapter(score))` at service startup. The default `app` uses `extract_demo`, and `demo_decision` unless you [load the applicability model](#load-the-applicability-model). Use the [injected classifier test](../tests/test_tracker.py) for a runnable example with synthetic probabilities.

The extractor receives a normalized, redacted `Notice`. Give the returned annotation an extractor identifier in `annotator_id`. The service validates all span offsets and evidence links before updating the session. Synthetic feeds always use `extract_demo`. The timeline rejects a notice with two deadlines in one event and uses the earliest of repeated start or event dates. A missing reference year remains unresolved. Inferred years appear in the UI.

Extraction runs outside the workspace lock, so the timeline stays readable while a model works. The service extracts two submitted notices at a time, one per workspace; change `max_extractions` in `create_app` to match the model's capacity. Set a timeout inside the extractor because the service cannot stop a running call. The scorer runs inside the workspace lock and rescores every task after a profile change, so keep it short.

Raise `InvalidInput` from [the error module](../src/app/errors.py) when an extractor cannot accept a notice, for example because of its length. `ValueError`, `LookupError` and `TypeError` count as invalid model output. Other exceptions count as an unavailable model.

The scorer receives one dictionary with event evidence, audience and condition text, source type, reference date, IDs and the five profile attributes. The reference date belongs to the notice that states the audience, so a study year kept from an earlier mail keeps its meaning. Identifiers support tracing. Exclude them from learned features. The scorer must apply the fitted transforms and return probabilities in `APPLIES`, `NOT_APPLIES`, `UNCLEAR` order. Map the artifact's classes explicitly. Ties abstain. A bare booster lacks the preprocessing pipeline. No model weights ship with this repository.

Pass the abstention threshold as `LightGBMAdapter(score, threshold)`. A firm label with a lower probability becomes `UNCLEAR`, and `lean` keeps the firm label as a hint. Rule outputs and synthetic test scores provide no estimate of model accuracy.

## Load the applicability model

`SMARTNOTICE_APPLICABILITY_MODEL` names a directory written by the [packaging tool](../tools/package_applicability_model.py). Without it, the demo rules decide. The service refuses to start when a file is missing or changed, when the lexicon differs from the one used in training, or when the `ml` extra is not installed.

```powershell
$env:SMARTNOTICE_APPLICABILITY_MODEL = "data/processed/applicability-model"
uv run --extra ml uvicorn smartnotice.app.api:app --no-access-log
```

The image includes the `ml` extra but no model. The second Compose file mounts the directory read-only:

```powershell
$env:SMARTNOTICE_MODEL_DIR = "./data/processed/applicability-model"
docker compose -f compose.yaml -f compose.model.yaml up --build
```

The [packaging record](../reports/validation-2026-12-25-applicability-model.md) lists the inputs and hashes of the current model. Its vocabulary comes from participant mail and web notices. Do not commit or share the directory before a person has reviewed that vocabulary for personal information.

A saved workspace keeps its stored decisions when the setting changes. The next profile change rescores all of them, and a revised notice rescores its own task.

## Ask about unclear tasks

The first matching row decides a task. `provider` names its source.

| Task | Label | `provider` |
|---|---|---|
| The student answered yes or no | `APPLIES` or `NOT_APPLIES` | `student` |
| Mail that names no audience and no condition | `APPLIES` | `mail-recipient` |
| Mail that names a condition but no audience | `UNCLEAR` | `mail-recipient` |
| Any other task | The scorer's label | `lightgbm` or `demo-rules` |

The mail rows assume that the school sent the message to this student. A forwarded message can break that assumption.

An unclear task asks one question:

1. If the audience names a cohort, degree level, major, program or status that the profile lacks, it asks for that field. The answer updates the profile and rescores every task.
2. Otherwise it quotes the audience and conditions and asks whether the task applies. This also happens when the profile already conflicts with the audience, or when the notice gives a study year without a date to convert it.

`yes` and `no` decide that task only and stay in force after a profile change. `prediction` then keeps the automatic decision. `unsure` keeps the automatic decision and hides the question. An unclear task accepts an `applies` answer even while it asks for a profile field, and an answered task accepts a new one. Other tasks return 409.

A revision keeps the answer while the audience and condition text is the same, ignoring case and spacing. New wording drops it, and the task is assessed again. The answer also ends when the same study year, such as `năm thứ hai`, can mean another admission year: in a new academic year, or when a notice dated from 1 July to 15 October leaves the academic year open. Two notices from that period in the same year count as the same meaning, so an answer given in early July stays after a notice from 10 October, even if a new academic year began between them. A merge keeps the answer of the target task and drops the answer of the folded one.

A profile change adds a history entry and a new version only when a label or provider changes. A new confidence, hint or question appears without either.

## Poll local sources

Use the session menu on localhost to copy the bearer token. Paste it at the hidden prompt of the [watcher CLI](../tools/watch.py). The CLI submits snapshots to the loopback service only. Select Refresh in the dashboard to see the results.

```powershell
uv run python tools/watch.py --mail path/to/approved-eml --consent-ref consent-001 --once
uv run python tools/watch.py --url https://example.invalid/notice --selector article --once
uv run python tools/watch.py --url https://example.invalid/notice --selector article --workspace
```

Replace the illustrative path, consent reference or URL with an approved source. The default parser requires the structured format above. Use synthetic inputs for demonstrations. Remove `--once` to poll every 60 seconds or set `--interval` to at least ten seconds. The client waits and resends a snapshot while the service is busy. A mail message that cannot be read, or whose content the service rejects, does not stop the poll: the client prints a count for each reason and continues with the next message. It skips rejected messages until it restarts. Any other failed poll stops it.

Mail polling reads a flat directory of exported `.eml` files in modification order, up to 525,000 bytes each. The consent reference must cover the entire selection. Use an opaque reference. The watcher hashes thread roots, falling back to the individual message hash. It does not access an inbox provider. The web watcher uses the [collector](../src/collectors/web.py) for robots checks, spacing and size limits, restricts redirects to the original origin and extracts the selected HTML region. The API accepts no arbitrary fetch URLs.

## Preview mail on your computer

The mail agent reads one folder or Gmail label and shows the redacted text that an upload would contain. It has no upload command, because the service has no route that accepts agent mail. The [application design](system-design-2026-12-22.md#read-mail-on-the-students-computer) describes the complete agent.

```powershell
uv run smartnotice agent connect folder path/to/school-mail
uv run smartnotice agent preview
uv run smartnotice agent status
uv run smartnotice agent disconnect
```

For Gmail, create a label such as `SmartNotice` and a filter that applies it to school mail. Turn on 2-Step Verification and create an [app password](https://support.google.com/accounts/answer/185833?hl=en). Then connect the label. The command prompts for the address and the app password.

```powershell
uv run smartnotice agent connect gmail --label SmartNotice
```

An app password opens the whole mailbox, and only the agent limits access to the label. The agent opens the label read-only and does not mark, move or delete messages. Revoke the app password in the Google account after `disconnect`.

`connect` selects mail from the last 30 days. Gmail uses the date when the message arrived, not when it received the label, and a folder uses the modification time of each `.eml` file. `preview` reports how many older messages it skipped. Run `smartnotice agent since 2026-10-01` to choose an earlier start without connecting again. `preview` prints ten messages, oldest first, or the number set by `--limit`. Check the text for names and personal details, because the filter does not find every identifier.

| Message result | Meaning |
|---|---|
| `unreadable` | The message has no usable text, or a header is malformed. |
| `too_long` | The prepared text exceeds 16,000 code points. |
| `too_large` | The message exceeds 25 MiB. |
| `gone` | Gmail did not return the message, usually because it left the label. The agent tries again while the label lists it. |
| `file_unavailable` | Another program holds the file. |

The address, the app password and the key for stream IDs are kept in the credential store of the operating system. The agent stops when that store is missing. The state file holds the folder or label, the start date and hashes of finished messages. It is `smartnotice/agent.json` under `%LOCALAPPDATA%` on Windows, or under `XDG_STATE_HOME` or `~/.local/state` elsewhere. Use `agent --state <path>` to choose another file. `disconnect` deletes the credential and the state but keeps the stream key, so threads keep their IDs after you connect again.

## Run with Docker

```powershell
docker compose up --build
```

The [image](../Dockerfile) runs one Uvicorn process as an unprivileged user and contains only the installed package. Its base images are pinned by digest. Compose binds localhost port 8000, keeps the filesystem read-only and limits memory, processes and log size. Check [service health](http://127.0.0.1:8000/health). Run `docker compose down` to stop it.

The process holds at most 64 bearer sessions in memory. The browser requests deletion when leaving the page. Inactive sessions lose access after 30 minutes and a cleanup task runs every 30 seconds. Restarting the service clears all sessions and unsaved workspaces. Compose keeps saved workspaces and accounts in the `saved-workspaces` volume; `docker compose down -v` deletes them. The CLI can keep a session active. Keep this configuration single-process, because sessions opened with one key share an in-memory workspace.

## Prepare a public deployment

Login is off by default, so anyone who can reach the service can create a session. The [team decisions](system-design-2026-12-22.md#settle-the-team-decisions) cover the host, stored data and when to [require a login](#manage-accounts-and-login). The dashboard cannot open a session while login is required. [Issue #11](https://github.com/NgTHung/smartnotice/issues/11) tracks the deployment. The image reads these variables in addition to the [school notice settings](#show-school-notices):

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8000` | Port inside the container. Compose does not pass it. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Comma-separated addresses or networks of the proxies in front of the service |
| `SMARTNOTICE_REQUIRE_LOGIN` | `0` | `1` requires a login for every new session |
| `SMARTNOTICE_DATABASE` | `/data/smartnotice.sqlite3` | File for [accounts and their encrypted data](#protect-stored-account-data) |
| `SMARTNOTICE_DATA_KEY_FILE` | empty | Data key file. Accounts are off without it. |
| `SMARTNOTICE_API_REFERENCE` | `0` | `1` serves the Swagger and ReDoc pages. Keep `0` in a public deployment. |
| `SMARTNOTICE_CLIENT_SESSIONS` | `32` | Open sessions allowed per client address, from 1 to 64 |
| `SMARTNOTICE_CLIENT_STARTS` | `600` | Sessions that one client address can start in an hour, from 1 to 10000 |
| `SMARTNOTICE_APPLICABILITY_MODEL` | empty | Directory of the [applicability model](#load-the-applicability-model). Empty uses the demo rules. |
| `SMARTNOTICE_STORE` | `/data/workspaces.sqlite3` | File for saved workspaces. The user of the container needs write access to its directory. |

Put the service behind a proxy that terminates TLS, and publish no other route to it. Name the exact address of the proxy in `FORWARDED_ALLOW_IPS`, for example `10.0.0.5`. Otherwise every visitor has the address of the proxy and shares one limit; the log then warns that the client address is private. Do not use `*` or a network that can contain clients, such as a campus range. A client with a trusted address can write any address into `X-Forwarded-For` and avoid the limits.

Every page load starts a session, so 600 starts an hour allow 30 people behind one router 20 loads each. A refused start returns `rate_limited`. Unknown workspace keys count as starts. Starts that fail because the service is full or cannot read its storage do not. People behind one router share an address, and IPv6 addresses count per /64 network. These limits keep one address from taking all sessions. They also slow down filling the store of 1,000 saved workspaces, which takes one address almost two hours at the default rate. They do not stop an attacker with many addresses.

Uvicorn accepts 200 connections at a time and answers further ones with a plain-text 503 that has no `code`. Idle connections count too, so one client could block every request, including the health check. The proxy must limit the connections per address and close idle ones. On a stop signal, it waits up to five seconds for running requests, then up to five for the school feed. Allow at least 15 seconds before the host kills the container.

Every response forbids caching, content type guessing and referrers. The content security policy lets pages load files from the service only and blocks embedding in other sites. The Swagger and ReDoc pages have no such policy, because they load scripts from a CDN. They share an origin with the dashboard, so a compromised script could read the workspace key saved in the browser. Both pages are therefore off unless `SMARTNOTICE_API_REFERENCE=1`. The schema at `/openapi.json` stays available.

Some hosts have no persistent disk. Saved workspaces and their calendar links then disappear with the container. Automatic redaction leaves human privacy review outstanding.
