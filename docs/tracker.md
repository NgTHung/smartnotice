# Build and demonstrate the student tracker

The tracker shows how a new notice changes a student's tasks. It keeps one timeline entry per event and follows reschedules, postponements and cancellations as the school revises a notice. The default app uses invented Vietnamese notices, a structured text parser and deterministic rules. You can test the integration without training models, accessing a mailbox or sharing research data.

This guide describes the code in this repository. The [application design](system-design-2026-12-22.md) records the plan for accounts, the notice queue, school subscriptions and the mail agent.

## Demonstrate a revision

Start the app using the [root instructions](../README.md#run-the-student-tracker). Without a data key file, each tab opens a new demo. With [accounts](#manage-accounts-and-login), select `Dùng thử với dữ liệu mẫu` on the login page.

1. Open `Hộp tin` and select `Đăng ký học phần`. The task has a K24 audience and a deadline of 18 December 2026. Enter `2025` as the admission year. The task moves out of eligibility.
2. Under `Nguồn tin`, select `Mô phỏng nhận tin` next to `Website trường`. The revised notice includes K25 and extends the deadline to 22 December. Compare the highlighted evidence and change history, then open `Lịch` → `Danh sách` and select `Tải .ics` to export an eligible deadline.
3. Run the web simulation again. The school postpones `Nộp hồ sơ học bổng`. Open it in `Hộp tin` to see the earlier notice and the unresolved credit requirement.
4. Run the simulation for `Email trường` twice. The first notice changes the submission channel and deadline. The second suggests combining `Đánh giá môn học kỳ 1` with `Đánh giá môn học`. Review the suggestion and choose `Gộp thông báo` or `Giữ riêng`.
5. Open a task and select `Chỉnh sửa` to correct the date. Use `Danh sách` to complete, cancel or reopen it.

Use `Nguồn tin` → `Thêm thông báo` for a synthetic example. Submit it again in the same stream with a different date to produce a revision.

```text
Đăng ký hội thảo | K24, K25 | Hạn 26/12/2026 | Moodle
Hội thảo AI | K24 | Diễn ra 08/01/2027 | Hội trường A
Hội thảo AI | Tạm hoãn
```

The demo accepts one action per prepared sentence with fields separated by pipes. Use a single line per action. The second field gives the audience. A field starting with `Hạn `, `Bắt đầu ` or `Diễn ra ` gives a `DEADLINE`, `START` or `EVENT_TIME` date. `Nếu ` marks a condition and `Hồ sơ ` marks a document. A field such as `Tạm hoãn`, `Hủy` or `Dời lịch` reports a change of plan and gets no span. `Hoãn sang 15/01/2027`, `Dời lịch: 30/12/2026` or `Gia hạn đến 30/12/2026` gives the new date. Dates use `/`, `-` or `.` between numbers; a dotted date needs its year. Other trailing fields are channels. Use `Tất cả sinh viên` for an explicit universal audience. Free-form notices need an extraction model.

For [BamiBERT web imports](interface.md#optional-bamibert-web-imports), select `Dùng BamiBERT` in `Thêm thông báo`. Provide the publication date only when verified. The service sends prepared text and the date to Hugging Face. Use synthetic text or public content reviewed and approved for this provider. You can close the dialog during extraction and check `Hộp tin` when it finishes.

Open the avatar to edit admission year, degree level, major, program and student status. Clear a field to remove its value. The demo rules use only the admission year. `Tải .ics` downloads any dated task you select, even if it is closed or its eligibility is unresolved. The [subscription](#subscribe-to-a-calendar) filters tasks separately.

## Manage a personal calendar

On `Lịch`, the `sự kiện cần kiểm tra` button opens the same list as `Hộp tin` → `Cần chú ý` across all dates and calendar filters. Both count each open school event once if it lacks a date, has unclear eligibility, awaits a merge decision or needs a date or status check. The button is yellow while any events need review and green at zero. The badge on the `Hộp tin` tab counts unread changes separately. After you open the inbox, the tab remembers which changes you have seen across reloads until you sign out.

Choose `Bổ sung ngày`, select the date type, pick the date and choose `Cập nhật lịch`. The dashboard opens the selected date after the server saves it. Adding a date to a postponed event leaves the school's postponement in place. An event stays on both review lists until all outstanding issues are resolved or the task is closed.

Drag or scroll each date or time column, or use the up and down arrow keys. Choose `Xong` to apply the highlighted row or `Hủy` to keep the previous value. The columns stop at each end. The date picker offers valid days from 1900 through 2030. Times run from 00:00 through 23:59.

Use `Thêm` for manual or weekly activities and mail. With a BamiBERT host configured, the `Từ email` tab sends pasted text or an `.eml` file to the service, which redacts it, extracts its tasks and adds them to the school timeline. The tab names the recipients and asks for consent. Without a host it only suggests a personal activity from plain UTF-8 text. The browser keeps personal activities, the pasted text for saved activities, preference notes and display edits in tab memory. Reloading or replacing the session clears them. Deadline edits for school events and academic profile changes are stored in your account when you are signed in.

For `Xác minh trạng thái`, check the original notice and select the status confirmed by the school. For `Ngày mâu thuẫn`, choose `Xác nhận ngày` to keep or correct each date, or `Không có ngày này` to record its absence. Opening the task clears ordinary alerts and leaves these decisions pending.

Select `Kiểm tra` to review a school event. `Mở trang gốc` opens the school page of a notice that the service read by address. Expand `Xem nội dung thông báo`, or `Xem nội dung email` for mail, to check highlighted evidence, required documents, conditions and original dates. Under `Chỉnh sửa`, `Dùng ngày nguồn` fills the selected date from the notice. Review it before saving. Source revisions invalidate local edits on the affected tasks. Profile changes can update eligibility without replacing the underlying source.

## Share a dashboard view

Copy the address bar to share a view. For example, `#demo/inbox` opens the sample inbox and `#calendar?date=2027-01-05&view=day` opens the selected day in the student's own calendar. Back and Forward restore the page, calendar view and selected school task. A demo starts with fresh sample data when opened in another tab.

An account link asks the visitor to sign in if needed. The visitor can open a linked task only if it exists in their own timeline. A link contains the task ID when a school task is open. Personal entries, filters and unsaved forms stay in the current tab. A localhost address works only on the computer running the app.

## Check for timeline updates

Under `Nguồn tin`, select the activity count next to a source to see its events. The counts separate sample activities from imports. The timestamp records the latest creation, revision, re-extraction or merge for that source, including samples. `Kiểm tra máy chủ` checks the service at `/health`. The service does not report the status of external watchers.

`Tự cập nhật lịch` starts enabled for each session. The active tab checks `GET /v1/changes?after=…` every 15 seconds and loads the timeline when it finds changes or the server reports discarded history. Checks pause during edits, on the account page, in hidden tabs and after one minute without interaction. Return to the tab or interact with it to resume. Select `Làm mới lịch` to check for changes without a history entry, such as a rotated calendar link.

The dashboard reuses task details while their versions and the student profile stay the same. If the server saves a change but the dashboard cannot load its details, select `Thử lại`. The dashboard reads the timeline again without repeating the change.

Run `uv run node --test tests/mail.test.mjs tests/frontend.test.mjs tests/dashboard.test.mjs tests/routes.test.mjs tests/session.test.mjs` with Node.js 24 to check local date boundaries, evidence rendering, review counts, session recovery, refresh behavior, mail import and pairing. The app itself runs directly from FastAPI.

## Divide integration work

| Owner | Entry point | Integration boundary |
|---|---|---|
| A | [Dashboard](../src/app/static/app.js), [API client](../src/app/static/api.js), [calendar export](../src/app/static/calendar.js) | Render `Board`, preserve event versions and show old and new values. FastAPI serves the assets directly. |
| B | [Input preparation and extraction](../src/app/extraction.py) | Provide an importable function that loads the model and returns a callable from `Notice` to `Annotation`. The [model processes](../src/app/model_processes.py) call it once each. |
| C | [Timeline](../src/app/timeline.py), [iCalendar output](../src/app/ical.py) | Match actions, record revisions and school status changes, handle corrections and merges, and return the sorted timeline and change feed. |
| D | [Decisions](../src/app/decisions.py), [mail snapshots](../src/app/watchers.py) | Package the fitted feature transforms with LightGBM, extend questions and connect authorized mail sources. |
| E | [Service](../src/app/api.py), [contracts](../src/app/contracts.py), [saved workspaces](../src/app/store.py), [accounts](../src/app/accounts.py), [account database](../src/app/database.py), [web snapshots](../src/app/watchers.py), [school listings](../src/app/web_feed.py), [Compose](../compose.yaml) | Own API compatibility, user authentication, the web collector boundary, image build and deployment. The [application design](system-design-2026-12-22.md#settle-the-team-decisions) records the team decisions. |

## Use the API without the dashboard

Set `SMARTNOTICE_API_REFERENCE=1` before starting the service, then open [Swagger UI](http://127.0.0.1:8000/docs). The page is off by default because it [loads scripts from a CDN](#prepare-a-public-deployment). Send `POST /v1/demo` with `{}`, or log in with `POST /v1/auth/login`. Copy the returned token into Authorize. Other clients send `Authorization: Bearer <token>`. To swap an open demo for a new one, send its token as `replaces` in `POST /v1/demo`. The service closes it when the new demo opens, and it does not count toward the demo limits. Keep tokens out of logs, query strings and commits.

A login token opens the timeline of its account, which all logins of that account share. A demo token starts with `demo-` and opens one temporary timeline in memory. Both work on the same timeline, event and profile routes. API version 2.0.0 removed `POST /v1/sessions`, `DELETE /v1/session` and the workspace key.

| Operation | Behavior |
|---|---|
| `GET /v1/auth` | Report whether the service offers accounts, registration and [checklists](#turn-requirements-into-questions), and the version of the storage notice. Needs no token. |
| `POST /v1/auth/register` | Create an account and return a login token. |
| `POST /v1/auth/login` | Exchange a username and password for a login token. |
| `POST /v1/auth/logout` | End the login sent as the bearer token. |
| `GET /v1/me` | Return the username and whether the account has a stored timeline. |
| `DELETE /v1/me` | Send `{"password":"..."}` to delete the account and everything stored for it. |
| `PUT /v1/workspace` | Send `{"terms_version":2}` to accept the current storage notice. This creates a timeline or updates the acceptance on an existing timeline. |
| `DELETE /v1/workspace` | Delete the stored timeline, profile, calendar link, paired computers and pending pairing code. The account stays. |
| `POST /v1/workspace/import` | Move a timeline that an earlier version [saved under a key](#move-a-timeline-saved-under-a-key). |
| `POST /v1/agents/pairing-codes` | Issue a one-use code for an account workspace with current terms. |
| `POST /v1/agents` | Exchange a code and computer name for an agent bearer token. |
| `GET /v1/agents` | List computers paired to the signed-in account. |
| `DELETE /v1/agents/{id}` | Revoke a computer paired to the signed-in account. |
| `GET /v1/agent/status` | Check an agent token and return the computer name and upcoming workspace deletion date, if due within 30 days. |
| `POST /v1/agent/notices` | Upload one redacted notice with an agent token. The request waits for the result. |
| `POST /v1/demo`, `DELETE /v1/demo` | Open or discard a demo. `{"empty":true}` starts without the synthetic notices. |
| `GET /v1/timeline` | Return the profile, the list of events, the sequence of the last change, remaining demo snapshots and the calendar path. Undated events sort last. |
| `GET /v1/events/{event_id}` | Return one event with its evidence, question, history and [page addresses](#add-a-school-page). The list omits them, because notices can be long. |
| `DELETE /v1/events` | Delete all events with their evidence, history and known notices. The profile, calendar link and paired computers stay. Returns `busy` while a notice is being read. |
| `DELETE /v1/events/{event_id}?version=1` | Delete the displayed version of an event with its evidence and history. |
| `POST /v1/notices` | Submit a web text snapshot or base64 MIME bytes with a consent reference. Each of these needs a non-identifying stream ID. Send `{"kind":"url","url":"<address>"}` for a [page of a followed school](#add-a-school-page). |
| `POST /v1/watchers/{source}/poll` | Advance the synthetic `web` or `email` feed once. Exhausted feeds leave state unchanged. |
| `GET /v1/changes?after=2` | Return transitions with a sequence above 2. Start from `last_change` of the timeline and use the last received sequence as the next cursor. If a later transition was [removed](#keep-the-timeline-bounded), the answer is 410 `history_removed`. |
| `PATCH /v1/events/{event_id}` | Send a version with `due`, `start`, `event_date` or `status`. The source evidence remains intact. |
| `POST /v1/events/{event_id}/seen` | Send the displayed version to clear ordinary alerts without changing the version. To resolve a pending status review, also send `confirm_status_review: true` and `verified_status` (scheduled, postponed or cancelled). This records an edit and increments the version. |
| `POST /v1/events/{event_id}/merge` | Send `{"version":1,"into":"<event_id>"}` to apply a suggested follow-up to the event it updates. |
| `POST /v1/events/{event_id}/separate` | Send the displayed version to dismiss a merge suggestion. |
| `GET /v1/events/{event_id}/calendar` | Download the event's dates as an `.ics` file. An undated event returns 422. |
| `POST /v1/events/{event_id}/answer` | Send the displayed version, field and answer. `{"version":1,"field":"cohort","value":2025}` fills in the profile, and `{"version":1,"field":"applies","value":"yes"}` decides that task only. See [Ask about unclear tasks](#ask-about-unclear-tasks). |
| `POST /v1/events/{event_id}/checklist` | Send the displayed version to turn the requirements of an unclear web task into questions. See [Turn requirements into questions](#turn-requirements-into-questions). |
| `PUT /v1/events/{event_id}/checklist` | Send the displayed version, the checklist ID and the answers, for example `{"version":1,"checklist":"<id>","answers":{"a":"yes"}}`. |
| `GET /v1/profile-options` | Return the values and Vietnamese labels for each profile field except the admission year. Needs no token. |
| `PUT /v1/profile` | Replace the whole profile and reassess all events. Known major and program names become codes, such as `CNTT`. Send `{}` to clear it. |
| `POST /v1/calendar` | Create the calendar link of an account and return its path. A demo gets a `conflict`. |
| `PUT /v1/calendar` | Send `{"name":"lich-hoc-cua-toi"}` to choose the calendar path, with or without an existing link. The service adds three random letters and returns the path. The previous URL returns 404. Repeating the current name returns the current path, so a client can safely retry. |
| `POST /v1/calendar/rotate` | Replace the calendar path with a random one. The previous URL returns 404. |
| `DELETE /v1/calendar` | Disable the calendar link. The timeline stays. |
| `GET /calendar/{token}.ics` | Serve the calendar to calendar apps without a bearer token. |
| `GET /v1/sources` | List the followed school listings with the result of their last check. Needs no token. |
| `GET /v1/sources/{source_id}/notices` | List the titles, links and dates of one source's notices. Needs no token. |

The [mail upload contract](interface.md#redacted-mail-from-paired-computers) defines the agent records, authorizations and responses.

The [OpenAPI file](openapi.json) mirrors [the running schema](http://127.0.0.1:8000/openapi.json). Regenerate it after editing routes or record types. The contract test checks for drift.

```powershell
uv run python tools/export_openapi.py
uv run pytest tests/test_tracker.py tests/test_watchers.py
```

## Manage accounts and login

With accounts enabled, choose `Đăng ký` to create an account or `Đăng nhập` to open one. Registration sends the username and password first. After you select `Đồng ý và tiếp tục`, the dashboard creates the workspace and saves the five academic fields separately. Leaving the page before accepting discards the draft profile. The avatar opens `Quản lý tài khoản`. Use `Xóa lịch` to delete the school tasks, notices and history while keeping the profile, calendar link and paired computers. Use `Xóa toàn bộ dữ liệu` to delete those as well while keeping the account, or `Xóa tài khoản` and confirm your password to remove both.

Visitors create their own accounts in the dashboard, and operators can also create them on the machine that runs the service. There is no forgotten-password route, because the service cannot send mail to verify the owner of an account. A user who forgets a password asks the operator for a reset. The operator must confirm that the request comes from the owner by other means.

Accounts need a data key file to encrypt workspace snapshots and calendar tokens. See the [stored-data table](#protect-stored-account-data) for readable metadata and hashed credentials. Create the key once, outside the repository and apart from the database.

```powershell
$env:SMARTNOTICE_DATA_KEY_FILE = "$HOME\.smartnotice\data.key"
uv run smartnotice account create-key $env:SMARTNOTICE_DATA_KEY_FILE
```

Set the same variable for the service and the commands below. Without it, the service offers only the demo, and registration and login return `storage_unavailable`. See [Protect stored account data](#protect-stored-account-data) for the backup and for errors at startup.

```powershell
uv run smartnotice account add student-01
uv run smartnotice account list
uv run smartnotice account reset-password student-01
uv run smartnotice account disable student-01
uv run smartnotice account enable student-01
uv run smartnotice account delete student-01
```

`add` and `reset-password` prompt for the password twice without showing it. Scripts can send one UTF-8 line with `--password-stdin`. A username has 3 to 32 characters from `a-z`, `0-9`, `.`, `_` and `-`. Choose names that do not identify a student. A password has 12 to 128 characters. The same rules apply to registration.

With Docker, add `compose.accounts.yaml`, which mounts the key file from the path in `SMARTNOTICE_DATA_KEY_FILE`, and run the account commands in the container:

```powershell
docker compose -f compose.yaml -f compose.accounts.yaml up --build -d
docker compose -f compose.yaml -f compose.accounts.yaml exec tracker /app/.venv/bin/smartnotice account add student-01
```

Pass both files to every Compose command. A plain `docker compose up` starts the service without the key, and it then refuses a database that holds accounts.

On a Linux host, the container user 10001 must be able to read the key file: `sudo chown 10001 <key file>`.

### Control registration

| Variable | Default | Meaning |
|---|---|---|
| `SMARTNOTICE_REGISTRATION` | `1` | `0` closes registration. Existing accounts still log in, and the CLI can add more. |
| `SMARTNOTICE_MAX_ACCOUNTS` | `1000` | Registration stops when this many accounts exist, from 1 to 100000. The CLI is not limited. |

Any other value stops the service at startup. Compose passes both variables to the container.

Each client address can send 40 registrations in an hour, including those for a taken username. Input that breaks a username or password rule does not count. The answer for a taken username reveals that the account exists. A registered account that does not accept the storage notice is deleted 12 hours after its registration, when its first login ends. One address can therefore hold at most 480 unused registrations. An accepted account has no expiry, so a client that accepts the notice for each account can still use up the limit. Delete such accounts with the CLI, or close registration when everyone has an account.

`SMARTNOTICE_REQUIRE_LOGIN` was removed. Stored data always needs a login, and the demo is always open. The service refuses to start while the variable is `1`.

### Follow a login

1. The user registers or logs in and gets a login token.
2. `GET /v1/me` returns `"workspace": false` until the user accepts the storage notice. Timeline routes return `workspace_required`, and nothing but the account and its logins is stored.
3. `PUT /v1/workspace` records the accepted version of the notice and creates an empty timeline.
4. The same login token then authorizes all timeline, event, profile and calendar routes.

The dashboard keeps the token in the storage of its tab, so closing the tab forgets it. A login lasts 12 hours and does not extend with use. Logout ends that login only. A password reset, `disable`, `enable` or `delete` ends every login of the account. Calendar URLs never need a login. The [school notice](#show-school-notices) routes stay public too.

After ten failed attempts for one username, the service rejects its logins until 15 minutes after the first of them, even with the right password. Anyone who knows a username can cause this pause.

Each client address can send 100 logins in 15 minutes, right or wrong, before it gets the same `too_many_attempts` answer. This keeps one client from occupying every password check with random usernames. IPv6 addresses count per /64 network, and people behind one router share an address. A login waits up to three seconds for a free check and then returns `busy`. Restarting the service clears all counts. Ten wrong passwords for `DELETE /v1/me` pause that route for the account, but not its logins.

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
| Agent tokens and pairing codes | SHA-256 hashes |
| Computer names and pairing and upload times, pairing code expiry | Readable |

Each password check uses 16 MiB, and the service runs at most four at a time. Accounts have no expiry, except [registrations that never accept the storage notice](#control-registration); `delete` removes the row. An account workspace ends 180 days after the later of the last login or storage notice acceptance. A running service deletes ended workspaces and registrations every 30 seconds, but older database backups still hold them.

Every change is saved before the service answers. If a storage error prevents a save, the timeline keeps its previous content and the request returns `storage_unavailable`. The process keeps an active timeline in memory while it is in use and for up to about five minutes after that. An expired workspace cannot be opened. Accept the storage notice again to start with an empty timeline.

Keep a backup of the key file apart from the backups of the database. Without the key, nobody can read the encrypted data. To change the key, create a second key file and put its line above the old one in the key file, then restart the service. New values use the first key. Keep the old line while the database or a backup may contain values sealed with it. Copy whole lines: the ID before the colon is derived from the key, so a damaged or mixed line is refused. Save the file as UTF-8. In Windows PowerShell 5.1, `>` writes UTF-16, which the service refuses.

The service refuses to start when the key file is missing or invalid, when it lacks a key that the database uses, or when the database holds accounts but `SMARTNOTICE_DATA_KEY_FILE` is not set. `add`, `reset-password` and `enable` stop for the same reasons. The error lists the IDs of missing keys, and `account list` shows under `data_keys` which accounts need them. Ended workspaces are deleted before the key check, also when it then fails, so they do not need their old key. `list`, `disable` and `delete` need no key, so an operator who lost it can still remove an account. With Docker, the service does not run without the key, so run these commands in a one-off container with the base file only:

```powershell
docker compose run --rm tracker /app/.venv/bin/smartnotice account list
docker compose run --rm tracker /app/.venv/bin/smartnotice account delete student-01
```

The service and the account commands also stop when `SMARTNOTICE_DATABASE` and `SMARTNOTICE_STORE` name the same file.

Disabling an account ends its logins and stops its calendar link. Its workspace stays until retention ends, and `enable` makes the same link work again.

Earlier versions kept accounts in `accounts.sqlite3`. That file is no longer read, and `SMARTNOTICE_DATABASE` refuses it, like any file that this version did not create. Create its accounts again under a new path and delete the old file. The service logs a warning while the old variable `SMARTNOTICE_ACCOUNTS` is set or an `accounts.sqlite3` file is beside the database. Opening a version 1 or 2 account database upgrades it to schema 3. The upgrade adds `agents` and `pairing_codes`, linked to the workspace. Version 1 also gains the expiry column for unused registrations. Earlier releases refuse the upgraded file. A database from a later release is also refused, and the error names its schema version. Run a release that supports it, because a new path starts without its accounts.

## Follow changes to an event

A stream represents one related set of notices. The tracker matches case-folded action text within that stream. Two identical actions in one snapshot cause a conflict, except in [schedule rows for different audiences](interface.md#optional-bamibert-web-imports), which become separate tasks. The same stream, source kind, submitted byte hash and reference date count as a replay, even after a later revision. A genuine return to an identical earlier snapshot therefore requires manual correction.

A renamed action or a follow-up in another stream becomes a new task. When its action contains, or closely matches, the action of a task from another stream, the new task carries a `suggestion` and appears under `Cần chú ý`. Merging applies the follow-up as a revision of the existing task, which keeps its ID, name and user status. Audience, condition and other details that the follow-up kept from its own earlier notices replace those of the existing task, with their evidence. If the follow-up has the same audience and no condition, the existing task keeps its condition. Later notices in either stream then revise the same task. The tracker never merges tasks without the user's confirmation, because similar actions such as `Đăng ký học phần` and `Hủy đăng ký học phần` can be different tasks. It rejects a merge between tasks that share a stream, because one page can list both.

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

Alerts collect in `attention` until the user opens the task or sends `seen`. The user's open, done or cancelled status survives every revision. For BamiBERT, wording about cancellation or postponement only prompts review. Other extractors use keyword rules on evidence sentences; a wording outside these lists leaves the event `scheduled`. Two known limits: `Diễn ra 20/12/2026 | Tạm hoãn` stays `scheduled` because the notice still states a date, and `Hoãn buổi ngày 20/12/2026` reads that date as the old one. Check the highlighted evidence before acting on a status change.

The history holds summaries, evidence sentences and source IDs. Only the current task holds the full prepared evidence. Web IDs hash submitted UTF-8 text. Mail IDs hash MIME bytes. Offsets follow the [data contract](interface.md#keep-offsets-stable).

A timeline imports one notice at a time and rejects others with `busy`, including those from another login of the account. Submit revisions in order and wait for each response before sending the next. The service applies revisions in the order it accepts them. An older mail or dated web notice retried after a newer one is recorded as `ignored`; web text without a publication date replaces the newer revision.

A submitted body must fit in 750,000 bytes and prepared text in 16,000 code points.

### Keep the timeline bounded

| Content of one timeline | Limit | At the limit |
|---|---|---|
| Tasks | 500 | A notice with a new task returns `session_full`. |
| Notice text kept as evidence | 4,000,000 code points in all tasks | A notice that adds text returns `session_full`. |
| History entries | 1,500 | The oldest entries go, reassessments first. Each task keeps its newest entry. |
| Known notices | 2,000 | The oldest is forgotten, so submitting it again counts as new. |

A full timeline still accepts edits, answers, merges and profile changes. `Xóa` in the task details makes room. It deletes the task, its evidence, its history and those of the tasks merged into it. The same notice does not restore a removed task with the same action wording. If a removed task combined several actions, another extractor can still return those actions separately. A changed notice in the same stream adds the task as a new one. `Xóa lịch` also forgets the known notices, so submitting one again restores its tasks. A paired computer does not send mail again that it already delivered.

For an account, the service also removes a task 90 days after its last date or its last history entry, whichever is later. It checks once a day and shortly after a start. Database backups keep removed tasks until the operator deletes the backups.

Sequences come from a counter and are never reused. A client that asks for changes after a sequence that precedes a removed entry gets `history_removed` and must load the timeline again.

## Show school notices

The service can follow the [configured university listings](collection.md#follow-listings-in-the-background) and show their latest notices under `Nguồn tin` → `Thông báo từ trường` in the dashboard. It follows none by default and then sends no request to any school. Set these variables before starting the service:

| Variable | Default | Meaning |
|---|---|---|
| `SMARTNOTICE_SOURCES` | empty | Comma-separated source IDs: `hcmus-student`, `uit-student`, `ueh-training`, `ueh-student` |
| `SMARTNOTICE_POLL_MINUTES` | `30` | Minutes between checks of one source, from 10 to 1440 |

```powershell
$env:SMARTNOTICE_SOURCES = "uit-student,ueh-student"
uv run uvicorn smartnotice.app.api:app --no-access-log
```

Compose passes both variables to the container. An unknown source or an invalid interval stops the service at startup with the name of the variable.

All visitors share one copy of each notice in memory, so a restart reads the listings again. The first check takes one to three minutes per source because requests are spaced. Notices appear as each page is read. The [collection guide](collection.md#follow-listings-in-the-background) defines the states, failure codes and warnings.

The routes return the redacted title, the original link and dates, but no notice text. `published` is an unverified date from the page. Use `id` and `revision` together to detect a changed title or text. A change to `published`, `date_status`, `warnings` or `removed` alone does not raise `revision`. The dashboard names a `conflict` or `invalid` date next to the notice. These notices reach neither the extraction model nor a timeline until a user adds a page or [follows the school](#follow-a-school-automatically), because nobody has reviewed them. The team [agreed](system-design-2026-12-22.md#settle-the-team-decisions) to add that step with an extractor on the service machine and to label the resulting tasks as unreviewed.

### Add a school page

Open `Nguồn tin` → `Thông báo từ trường` and enter the address of a notice to read its tasks into the current timeline. The service accepts pages on the site of an enabled source only, and refuses any other address before sending a request. Paste the text of other pages instead.

The page follows the same robots rules, request spacing and [selectors](collection.md#follow-listings-in-the-background) as the background checks. The service derives the stream from the page address, so submitting a changed page again revises its tasks, also when the page returns to an earlier version. Tracking parameters such as `fbclid` and `utm_source` are removed from the address, and equivalent percent-encodings and dot segments count as one address. Addresses with and without a trailing slash count as one page only if its canonical link names one of them. The date on the page is unverified, so a deadline without a year stays unresolved.

The workspace saves the public address of the page with its tasks. `page_urls` in the task detail maps each stream of the task to that address, so a task merged from several pages has one for each. Mail and pasted text have no address. A task saved without one uses the address of the same notice in the current school listing. If the page is not listed, add it again to save its address. Deleting the last task of a page deletes the address.

The newest copy that a submission or a background check read in the last 10 minutes answers without a request or a wait. Otherwise the submission waits up to 25 seconds for its turn at the site and up to 25 more for the spacing between its own requests, then returns `busy`. When a site asks for a pause or its robots.txt cannot be read, submissions and background checks both wait until the pause ends. `paused_until` in `GET /v1/sources` shows that time.

These limits apply to pages that need a request:

| Limit | Scope | Response above it |
|---|---|---|
| 20 pages an hour | One client address and source | `rate_limited` |
| 60 pages an hour | One source | `rate_limited` |
| 4 pages read or waiting | One source | `busy` |
| 1 page at a time | One workspace | `busy` |

Missing and rejected pages count as well. IPv6 addresses count per /64 network, and people behind one router share an address. Other notices can be added to the workspace while a page is read. If one is being imported when the read ends, the submission returns `busy`, and a retry uses the copy just read.

Keep `Dùng BamiBERT` selected when reading a public school page in ordinary prose. The service sends the redacted text and the verified publication date, if available, to the team worker when configured. If the worker is unconfigured or unavailable, the service can send the same fields to the Hugging Face Space. This path does not require prior human review. Check the evidence for each extracted task before acting on it. The unchecked option uses the service's local extractor, which reads only the pipe-delimited format in the default setup. [BamiBERT import contract](interface.md#optional-bamibert-web-imports)

### Follow a school automatically

The [watcher CLI](../tools/watch.py) can submit each new or changed notice of a school for you. It needs the service address, the ID of an enabled source and the login token from `Tài khoản sinh viên` → `Công cụ dòng lệnh`. It runs on your own computer and stops when you close it.

```powershell
uv run python tools/watch.py --school uit-student --service https://tracker.example.invalid
```

Omit `--service` for a service on the same computer. Other addresses must use HTTPS, because the CLI sends your login token. Add `--once` for a single pass. Otherwise it checks the listing every 60 seconds, or at the `--interval` you set.

The first pass adds tasks from every notice that the service lists, including notices whose deadline has passed. Later passes submit only notices with a new version. After a restart the CLI offers every notice again, and the timeline skips the versions it already holds. Pages read more than 10 minutes ago count toward the hourly limits above.

The tasks come from the [BamiBERT worker](#run-the-bamibert-worker) only. The CLI never uses the Hugging Face Space, because one listing could use up its hourly quota. While the worker is offline, the CLI waits for the next poll. It prints a count for each outcome. A notice without a task, or with a result that the service rejects, is not sent again until its text changes or the CLI restarts. An unreadable page and an hourly limit wait for the next poll. Check every task against the original notice, because nobody has reviewed it.

## Subscribe to a calendar

Log in, open the `Tài khoản sinh viên` menu and choose `Đồng bộ lịch` → `Tạo liên kết`. A demo has no calendar link. Add the URL to a calendar app as a subscription: `Mở ứng dụng lịch` uses the `webcal:` scheme, and Google Calendar accepts the `https:` URL under "From URL". The app downloads the calendar again on its own schedule, so later reschedules reach it without another import.

The calendar lists events that apply to the profile and that the user has not cancelled. Each date becomes an all-day event. The UID combines the event ID and the date field, and `SEQUENCE` follows the task version, so a calendar replaces an entry after a reschedule. A source cancellation exports `STATUS:CANCELLED` with a `[Hủy]` prefix. The calendar marks other tasks `TENTATIVE` if the school status is unknown or postponed, or the task awaits a date or status check. A postponed event without dates leaves the calendar. Only action names, dates and status leave the service.

A new link ends in a random code of 16 lowercase letters and digits, such as `/calendar/k7mq2x9fhatw4bnr.ics`. `Đặt tên liên kết` lets you create or replace a link with a name of 12 to 40 lowercase letters, digits or hyphens, followed by three random letters, as in `/calendar/lich-hoc-cua-toi-xqk.ics`. Saving the current name again keeps the link, so use `Đổi liên kết` to disable a link that others know. Links from earlier versions keep working.

Anyone with the calendar URL can read the task names and dates, and the service does not limit guesses. The three letters have 13,824 combinations, which a program can try, so choose a name that others cannot guess, without a username or student ID. `Đổi liên kết` and a changed name disable the old URL, and `Ngừng chia sẻ` disables it without a replacement. All three keep the timeline.

The [course proposal](assignment.md) asks that user content and profiles not be stored after a session. The demo follows that rule. The team [agreed](system-design-2026-12-22.md#settle-the-team-decisions) to store a timeline after the user accepts the storage notice. It holds prepared, redacted notice text, the public addresses of school pages, the change history and the profile, but no raw MIME bytes or consent references. Automatic redaction leaves human privacy review outstanding.

Calendar apps on another machine, including Google Calendar, need a public HTTPS deployment ([#11](https://github.com/NgTHung/smartnotice/issues/11)). On localhost, a calendar app on the same computer can subscribe to `http://127.0.0.1:8000/calendar/<token>.ics`.

## Move a timeline saved under a key

Earlier versions saved a timeline under a workspace key in an unencrypted file at `SMARTNOTICE_STORE`, by default `data/tracker/workspaces.sqlite3`. The service writes no new rows to it. Existing calendar URLs keep working until a row ends, 90 days after its last change.

A user with an empty account timeline can enter the key under `Đồng bộ lịch` → `Khóa lịch cũ` in the `Tài khoản sinh viên` menu. If the browser remembers a key, the dashboard offers to move the old timeline as soon as you accept the storage notice. Select `Chuyển lịch vào tài khoản` to confirm. The move keeps the tasks, history and calendar URL and deletes the old row. Profile fields already set in the account stay, and the old profile fills the empty ones. An account that has a calendar link gets a `conflict`, because each account has one link. Remove the new link first; the old URL then works for the account. If the account had tasks before, clients that follow its changes get `history_removed` and load the timeline again. After ten unknown keys within 15 minutes, the account has to wait. Without a data key file, the service has no accounts, so old timelines cannot be opened, only their calendars.

## Handle errors

Every error body holds a stable `code` and a `detail` message for display. Branch on `code`. Messages never quote the submitted notice.

| HTTP | `code` | Client action |
|---|---|---|
| 401 | `session_required` | Open a new demo. The previous one closed, expired or was lost in a restart. |
| 401 | `login_required` | Log in again. The login is missing, expired or ended. |
| 401 | `invalid_credentials` | Ask for the username and password again, or request a new code for a failed pairing. A disabled account gives the same login answer. |
| 401 | `agent_revoked` | Pair the computer again. |
| 403 | `registration_closed` | Ask the operator for an account. |
| 404 | `not_found` | Refresh the timeline or check the path. A source may not be enabled on this server. A calendar or an old workspace key may have expired or been deleted. |
| 405 | `method_not_allowed` | Use a method listed in the OpenAPI file. |
| 409 | `conflict` | Refresh before resubmitting a stale version, answer, merge or snapshot. Choose another username if it is taken. Remove the calendar link before moving an old timeline. Split notices with ambiguous actions or deadlines. Revoke a paired computer before requesting a sixth. |
| 409 | `workspace_required` | Show the storage notice and send `PUT /v1/workspace` after the user accepts it. |
| 409 | `terms_outdated` | Accept the current storage notice in the dashboard before requesting a pairing code or uploading mail. |
| 409 | `agent_outdated` | Update the agent to a supported privacy filter version before uploading mail. |
| 409 | `session_full` | Tell the user that the timeline is full. Remove tasks before adding the notice. |
| 410 | `history_removed` | Load the timeline again and continue from its `last_change`. |
| 413 | `too_large` | Send a body under the size limit with a `Content-Length` header. |
| 422 | `invalid_input` | Correct the request or the notice format. |
| 422 | `page_rejected` | Show the message. The page is missing, not allowed by robots rules or not a readable student notice. |
| 422 | `no_events` | Tell the reader that no task was found. The input itself was readable. |
| 429 | `rate_limited` | Wait for the `Retry-After` seconds. This network opened too many demos or submitted too many demo notices, or too many pages of one school were submitted, by this network or in total. The request may also exceed a checklist or BamiBERT Space limit. |
| 429 | `too_many_attempts` | Wait for the `Retry-After` seconds before another login, registration, account deletion, workspace move or pairing. |
| 500 | `internal` | Report the failure. The service log holds the exception type and code location. |
| 502 | `model_invalid_output` | Report the model. Its offsets, labels, probabilities or checklist break the contract. |
| 502 | `page_unavailable` | Retry later, after the `Retry-After` seconds if given. The school site failed or asked for a pause. |
| 503 | `model_unavailable` | Retry later, after the `Retry-After` seconds if given. |
| 503 | `extraction_timeout` | Offer to submit the notice again. Its extraction reached the time limit and nothing was saved. |
| 503 | `busy`, or no JSON body | Wait for the `Retry-After` seconds and send the same request. The timeline is importing another notice, reading a page or waiting for a checklist, the school site is slow, or the extractor, page readers, checklist calls, demo pool, demo notices or password check are at their limit. |
| 503 | `storage_unavailable` | Tell the user that nothing was saved and send the request again later. Accounts have no data key, the account limit is reached, or the database cannot be read or written. |

## Connect the selected models

Call `create_app(models=ModelProcesses(load), predict=LightGBMAdapter(score))` at service startup. `load` is a function without arguments that loads the extraction model and returns the extractor. Python must be able to import it by name, because each [model process](../src/app/model_processes.py) starts fresh and calls it once. The default `app` runs `extract_demo` in these processes, and uses `demo_decision` unless you [load the applicability model](#load-the-applicability-model). Tests can pass a callable as `create_app(extract=extractor)`, which runs inside the service and has no time limit. Use the [injected classifier test](../tests/test_tracker.py) for a runnable example with synthetic probabilities.

The extractor receives a normalized, redacted `Notice`. Give the returned annotation an extractor identifier in `annotator_id`. The service validates all span offsets and evidence links before updating the session. Synthetic feeds always use `extract_demo`. Except for [BamiBERT imports](interface.md#optional-bamibert-web-imports), the timeline rejects a notice with two deadlines in one event and uses the earliest of repeated start or event dates. A missing reference year remains unresolved. Inferred years appear in the UI.

Extraction runs outside the workspace lock, so the timeline stays readable while a model works. BamiBERT uses separate slots and its own HTTP timeout. The local service extracts two submitted notices at a time, one per workspace and at most one from a demo. To change this, set `count` in `ModelProcesses` and `max_extractions` in `create_app` to the same number. Each process holds its own copy of the model, so check the memory of the host first. The scorer runs inside the workspace lock and rescores every task after a profile change, so keep it short.

An extraction that takes longer than `SMARTNOTICE_EXTRACTION_TIMEOUT` seconds returns `extraction_timeout`. The service then kills that process and starts another, while the API and the second process continue. A process that crashes returns `model_unavailable` and is replaced as well. A process that fails to load its model is started again after a delay that grows from one second to one minute. The health check does not report this; the service log does. A submission waits up to five seconds for a loaded process and then returns `busy`.

Raise `InvalidInput` from [the error module](../src/app/errors.py) when an extractor cannot accept a notice, for example because of its length. `ValueError`, `LookupError` and `TypeError` count as invalid model output. Other exceptions count as an unavailable model.

The scorer receives one dictionary with event evidence, audience and condition text, source type, reference date, IDs and the five profile attributes. The reference date belongs to the notice that states the audience, so a study year kept from an earlier mail keeps its meaning. Identifiers support tracing. Exclude them from learned features. The scorer must apply the fitted transforms and return probabilities in `APPLIES`, `NOT_APPLIES`, `UNCLEAR` order. Map the artifact's classes explicitly. Ties abstain. A bare booster lacks the preprocessing pipeline. No model weights ship with this repository.

Pass the abstention threshold as `LightGBMAdapter(score, threshold)`. A firm label with a lower probability becomes `UNCLEAR`, and `lean` keeps the firm label as a hint. Rule outputs and synthetic test scores provide no estimate of model accuracy.

## Run the BamiBERT worker

The worker loads the BamiBERT checkpoint on a team computer with CUDA. Ask a team member for the checkpoint directory. The weights stay outside Git, and the worker verifies their hashes before loading the model. From the repository root on that computer, set a nonblank ASCII bearer token and run the worker with the `bamibert` extra.

```powershell
$env:SMARTNOTICE_WORKER_TOKEN = '<shared ASCII token>'
$checkpointDirectory = '<checkpoint directory>'
$workerAddress = '<private worker address>'
uv run --extra bamibert smartnotice worker --model $checkpointDirectory --host $workerAddress --port 8100
```

The worker uses HTTP without TLS. Bind it to an address on a private encrypted network such as Tailscale that the service can reach. Do not open a router port. Both `GET /health` and `POST /v1/extract` require the bearer token. The health response reports the checkpoint identifier.

Set the worker URL and the same token in the tracker service environment, then restart the service or recreate its Compose container. Keep credentials out of browser code and version control.

```powershell
$env:SMARTNOTICE_WORKER_URL = 'http://<private worker address>:8100'
$env:SMARTNOTICE_WORKER_TOKEN = '<shared ASCII token>'
```

For the optional fallback, also set `SMARTNOTICE_HF_TOKEN` to a read token scoped to the team's private Hugging Face Space. Either host can be configured on its own. The service does not load the checkpoint and needs neither PyTorch nor Transformers. See the [import contract](interface.md#optional-bamibert-web-imports) for routing and limits.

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

A stored timeline keeps its decisions when the setting changes, except that unclear mail applies in the dashboard and in the calendar subscription. The next profile change rescores all of them, and a revised notice rescores its own task.

The model and the questions compare the profile with [cues](../src/modeling/audience_cues.py) in the audience text. What follows `trừ`, `ngoại trừ`, `không bao gồm` or `không áp dụng` is excluded, up to the end of the clause or the closing bracket:

| Exclusion | Comparison with the profile |
|---|---|
| A major, program or status, such as `trừ khoa CNTT` | Conflicts with that value and matches any other value. A missing value leads to a question. |
| A narrower group, such as `trừ K23 khoa Hóa học` | No comparison. The audience counts as one that the profile cannot express. |
| A name outside the [lexicon](../src/modeling/applicability_lexicon.json), such as `Toán` in `trừ Toán và CNTT` | The same for that name. `CNTT` is still compared. |

A conflict is an input of the model, which can still find the task unclear. `khoa CNTT` and `ngành CNTT` are the same code, so a student of another major in that faculty counts as not excluded.

## Ask about unclear tasks

The first matching row decides a task. `provider` names its source.

| Task | Label | `provider` |
|---|---|---|
| The student answered yes or no | `APPLIES` or `NOT_APPLIES` | `student` |
| The student submitted a [checklist](#turn-requirements-into-questions) and the answers settle the task | `APPLIES` or `NOT_APPLIES` | `student-checklist` |
| Mail that names no audience, or whose scorer label is `UNCLEAR` | `APPLIES` | `mail-recipient` |
| Any other task | The scorer's label | `lightgbm` or `demo-rules` |

The mail row assumes that the school chose the recipients, so mail asks no question. Mail whose audience the scorer firmly excludes keeps `NOT_APPLIES`. A forwarded message, or one sent to a whole faculty, applies when the scorer is unsure. `prediction` then keeps the scorer's result, and the dashboard shows it beside the reason. The student can select `Không áp dụng cho tôi`, which sends `no` and removes the task from the calendar subscription.

An unclear task asks one question:

1. If the audience names a cohort, degree level, major, program or status that the profile lacks, it asks for that field. The answer updates the profile and rescores every task.
2. Otherwise it quotes the audience and conditions and asks whether the task applies. This also happens when the profile already conflicts with the audience, or when the notice gives a study year without a date to convert it.

`yes` and `no` decide that task only, replace a submitted checklist and stay in force after a profile change. `prediction` then keeps the automatic decision, or the scorer's result for mail that the scorer found unclear. `unsure` keeps the automatic decision and hides the question. An unclear task accepts an `applies` answer even while it asks for a profile field. So does a task that `mail-recipient` decided, and an answered task accepts a new answer. Other tasks return 409.

A revision keeps the answer while the audience and condition text is the same, ignoring case and spacing. New wording drops it, and the task is assessed again. The answer also ends when the same study year, such as `năm thứ hai`, can mean another admission year: in a new academic year, or when a notice dated from 1 July to 15 October leaves the academic year open. Two notices from that period in the same year count as the same meaning, so an answer given in early July stays after a notice from 10 October, even if a new academic year began between them. A merge keeps the answer of the target task and drops the answer of the folded one.

A profile change adds a history entry and a new version only when a label or provider changes. A new confidence, hint or question appears without either.

## Turn requirements into questions

A profile cannot tell whether a student has 90 credits or belongs to a poor household. With a configured language model, the service splits the audience and condition of a web notice into short questions, each with a quote from the notice. The student answers them, and code derives the decision from the answers.

`checklist_available` in the task detail is true when the service can write a checklist. The task is then open and unclear, comes from web notices only, names an audience or a condition, belongs to an account and waits for no profile field. Choose `Tạo câu hỏi theo điều kiện` to request the checklist, or answer the general question directly.

### Read a checklist

Each item holds a `quote` with its offsets, a `question`, the answer that `expects` names, and an optional `profile` rule. Each list in `routes` names the items of one complete way to qualify. The decision follows from the answers:

- `APPLIES` when every item of one route is met.
- `NOT_APPLIES` when each route has an item that is not met.
- Otherwise the automatic decision stays. This covers `unsure` and missing answers.

An item with a profile rule takes its answer from the profile unless the student answers it. The service drops a rule from an item that expects `no`, unless the rule lists `excluded_statuses`, because a model can describe the excluded students there and reverse the decision. `profile_answers` in the task detail lists those answers. A checklist decides nothing before the student submits it.

A revision keeps the checklist while the audience and condition keep their meaning and every quote remains in the notice. Otherwise `outdated` becomes true and the decision falls back to the automatic one. A new checklist takes over the answers of items with the same quote and question.

### Know what the service sends

| Sent to the provider | Never sent |
|---|---|
| The prepared text of the web notices behind the task, their dates, the action, and the quoted audience and conditions | Mail, the profile, answers, the username and task IDs |

Paired mail uses the BamiBERT worker and Hugging Face Space for task extraction. [Connect mail from your computer](#connect-mail-from-your-computer)

A task with details from mail never qualifies for a checklist, even when a web notice revised it later. The service cannot recognize private text that a user pastes as a web notice. The dashboard therefore asks users to add public web text only.

Checks reject a model answer when a quote is not in the notice, a stated audience or condition has no question, a rule names an unknown code, or a question holds a link. They cannot find a requirement that the extractor missed, a question that misstates its quote or a wrong route. The form shows the full audience and condition text so the student can compare. The [evaluation protocol](evaluation.md) defines how to measure these errors.

### Configure the provider

The service calls an OpenAI-compatible chat completions endpoint. The model must follow instructions in Vietnamese and return JSON.

| Variable | Default | Meaning |
|---|---|---|
| `SMARTNOTICE_CHECKLIST_MODEL` | empty | Model name at the provider. Checklists are off without it. |
| `SMARTNOTICE_CHECKLIST_KEY` | empty | API key. The service refuses to start with a model and no key. |
| `SMARTNOTICE_CHECKLIST_URL` | `https://api.featherless.ai/v1` | HTTPS base address without credentials or query |
| `SMARTNOTICE_CHECKLIST_DAILY` | `200` | Provider calls of the whole service in one UTC day, from 1 to 100000 |

An account can request 20 new checklists an hour, and two calls run at once. A call may wait 45 seconds for data. An answer that is still arriving 45 seconds after the start of the call ends as `model_unavailable`, and one over 1 MiB counts as defective. A defective answer is requested once more, and that call counts toward the day. If the second answer is defective too, the same notice gets `model_invalid_output` for 10 minutes without a further call, for every account. Students with the same notice share one result, which counts for none of them. The 500 latest results and the counts stay in memory until a restart. The log holds the HTTP status, the error type or the failed check, but no text.

Read the provider's terms before you connect it. The [Featherless plans page](https://featherless.ai/docs/plans), read on 2026-12-30, describes the Chat plan as personal use and Pay-As-You-Go as the plan for application backends.

## Poll local sources

Open the `Tài khoản sinh viên` menu, expand `Công cụ dòng lệnh` and copy the token. Paste it at the hidden prompt of the [watcher CLI](../tools/watch.py). With `--mail` and `--url`, the CLI submits snapshots to the loopback service only. To follow a listing of the service, see [Follow a school automatically](#follow-a-school-automatically). Select `Làm mới lịch` in the dashboard to see the results.

```powershell
uv run python tools/watch.py --mail path/to/approved-eml --consent-ref consent-001 --once
uv run python tools/watch.py --url https://example.invalid/notice --selector article --once
```

Replace the illustrative path, consent reference or URL with an approved source. The default parser requires the structured format above. Use synthetic inputs for demonstrations. Remove `--once` to poll every 60 seconds or set `--interval` to at least ten seconds. The client waits and resends a snapshot while the service is busy. A mail message that cannot be read, or whose content the service rejects, does not stop the poll: the client prints a count for each reason and continues with the next message. It skips rejected messages until it restarts. Any other failed poll stops it. A login token ends after 12 hours, and the CLI then asks for a new one at the next start.

Mail polling reads a flat directory of exported `.eml` files in modification order, up to 525,000 bytes each. The consent reference must cover the entire selection. Use an opaque reference. The watcher hashes thread roots, falling back to the individual message hash. It does not access an inbox provider. The web watcher sets `preserve_extractor: true` so a repeat poll of the same notice cannot undo a manual BamiBERT import. A changed page still goes through local extraction. The web watcher uses the [collector](../src/collectors/web.py) for robots checks, spacing and size limits, restricts redirects to the original origin and extracts the selected HTML region. The API accepts no arbitrary fetch URLs.

## Connect mail from your computer

The mail agent turns messages from one folder of exported `.eml` files or one Gmail label into tasks in your stored timeline. Install SmartNotice on the computer that reads the mail. [Set up the package with uv](../README.md#install-and-run).

### Pair the computer and choose mail

1. Sign in to the tracker and set up your stored timeline if prompted. If registration is closed, ask the operator for an account. Open `Nguồn tin` → `Kết nối email` → `Tạo mã ghép nối`. An existing workspace with version 1 of the storage notice can use the rest of the tracker. The dashboard asks existing workspace users to accept version 2 only when they request a code to connect mail. Read it and select `Đồng ý và tạo mã` to get a code. [Control registration](#control-registration)
2. In a terminal on your computer, run the pairing command with the address shown in the dashboard and enter the code at the `Pairing code:` prompt. A code works once within ten minutes. `Tạo mã ghép nối` replaces any unused one. You can pair up to five computers. Set `--name` to choose the name in the dashboard, up to 40 characters. The default uses the computer's host name. Select `Làm mới danh sách` to see the new pairing and clear the used code.
3. Pick one source and run its `connect` command. Check the redacted text with `preview`.

```powershell
uv run smartnotice agent pair https://tracker.example.invalid --name "School laptop"
uv run smartnotice agent connect folder path/to/school-mail
uv run smartnotice agent preview
```

Replace the example address with your tracker origin. The agent requires HTTPS except for a loopback address on your computer. It rejects redirects and origins with a path, credentials, query or fragment. If the service moves to another address, get a code from the dashboard at the new address and pair again.

For Gmail, create a label such as `SmartNotice` and a filter that applies it to school mail. Turn on 2-Step Verification and create an app password. The command prompts for your Gmail address and the app password. [Google app passwords](https://support.google.com/accounts/answer/185833?hl=en)

```powershell
uv run smartnotice agent connect gmail --label SmartNotice
```

The app password grants access to the mailbox. The agent opens the chosen label read-only and preserves the messages' unread state. A folder connection is filtered by each file's modification time and reads exported files in that order. Gmail filters by arrival date and reads in IMAP UID order. The message's Date header supplies the extraction reference date.

`connect` sets the start date to 30 days before the computer's current date. Use `uv run smartnotice agent since 2026-10-01`, replacing the date with your desired start date, to keep the same connection and finished-message history. `preview` displays up to ten waiting messages by default. Set `--limit` to change that number. When it finds older messages outside the start date, it reports how many it skipped.

### Review and send

```powershell
uv run smartnotice agent run
```

The first upload requires a terminal for both the automatic preview and confirmation. When there is readable waiting mail, the agent prints redacted text and names the tracker address and the two places that can read it. Check for missed names and other personal details. Type `yes` at `Type yes to send:` only if you agree to send messages from this source, including later arrivals. If the agent prints `No readable mail is waiting. The agent asks for confirmation when mail arrives.`, it waits for readable mail. Later runs can be unattended. A new pairing or mail connection requires another confirmation. The separate `preview` command can write to redirected output. Refresh the timeline in the dashboard after your first upload.

The tracker applies its privacy filter again. It sends the prepared text and reference date first to the SmartNotice team's BamiBERT worker when configured. A configured Hugging Face Space handles fallback when the worker cannot answer, or serves as the extractor when the worker is unconfigured. The Space accepts up to 12,000 code points, with a limit of four requests per client address and 12 across the service in a rolling hour. IPv6 addresses share a limit per /64. Each account can submit up to 120 agent uploads in a rolling hour across all its computers. Processing a backlog through the Space can take hours. If neither extractor is configured, pairing works and uploads wait with `model_unavailable`. Use invented mail for a demonstration. [Configure a worker or Space](#run-the-bamibert-worker) · [Research collection rules](collection.md)

The agent sends one message at a time and waits five minutes after each pass. Add `--once` to stop after one pass, or press Ctrl+C to stop a running agent. The upload contains prepared text and delivery metadata. Raw MIME, address and subject headers, attachment bytes and mailbox credentials stay on the computer. The redacted text can still contain personal details that the filter missed. [Mail upload fields](interface.md#redacted-mail-from-paired-computers)

### Read the agent replies

A pass prints counts as `<count> <code>` and suppresses repeated summaries. During preview, a message rejection appears as `Not sent: <code>`. The CLI prefixes errors that stop the command with `smartnotice:`.

| Result | What the agent prints and does |
|---|---|
| Tasks added or changed, or a successful receipt with zero changes | Counts `sent` and marks the message finished. The service returns zero for a known duplicate. |
| The extractor finds no task | Counts `no_events` and marks the message finished. |
| The service rejects the message or model output | Counts `invalid_input`, `model_invalid_output`, `conflict` or `too_large` and marks the message finished. More than 60 extracted tasks returns `invalid_input`. |
| The agent rejects the message locally | Counts `unreadable` when it cannot prepare usable text, `too_long` above 16,000 prepared code points, or `too_large` above 25 MiB of raw mail. A file is also `unreadable` when an extra blank line or similar damage cut off its headers, when it has no `From` header or when its text was never decoded from base64. Its text could then hold headers or names that the filter cannot recognize. The agent marks the message finished and reports these counts even before confirmation. |
| A file is temporarily unreadable or Gmail does not return a listed message | Ends the pass with `file_unavailable` or `gone` so later mail waits. For a file it prints the local filename. If a file or message leaves the folder or label, the next listing can continue without it. |
| A request fails or the service cannot process it yet | Prints `Pass ended (<code>)`, for example with `unavailable`, `model_unavailable`, `storage_unavailable`, `busy`, `extraction_timeout` or `rate_limited`. For an upload it adds `for mail dated <date>`, using `missing` when there is no reference date. The message remains waiting for the next pass. The agent uses its five-minute pause. |
| Timeline full | Prints `Pass ended (session_full) for mail dated <date>. Remove tasks in the dashboard`. The message remains waiting. |
| Pairing refused | On `agent_revoked` or `workspace_required`, clears the saved pairing and stops with `` Pair this computer again with `smartnotice agent pair` ``. |
| Privacy filter too old | On `agent_outdated`, stops with `Update the agent before uploading mail`. |
| Storage notice outdated | On `terms_outdated`, stops with `Accept the current storage notice in the dashboard first`. Open `Nguồn tin` → `Kết nối email` → `Tạo mã ghép nối` to review it. |

When an upload keeps ending the pass, it can hold back later mail. Use the printed date and code to identify it. If you choose to skip it, move the message out of the folder or remove the Gmail label. The tracker can leave the deadline blank when a clock time appears beside the date, as in `trước 17h00 ngày 18/01/2027`. Check the original deadline evidence in the dashboard before acting.

### Check or revoke the connection

Run `uv run smartnotice agent status` to see the selected source, start date, finished count and paired service when present. A successful pairing check prints `Service connected.` In the last 30 days of the workspace it also prints `Workspace deletion date: <date>` in UTC. `run` prints the deletion date on the first status check that reports one and when the reported date changes. Sign in on the dashboard to extend storage. If the service refuses the pairing with `agent_revoked` or `workspace_required`, `status` clears it and asks you to pair again.

To stop a computer from uploading, open `Nguồn tin` → `Kết nối email`. Find it under `Máy tính đã kết nối` and select `Ngắt kết nối`. `Gửi thư gần nhất` shows the last request that passed the pairing, terms and filter checks, the hourly limit and the concurrent-import check. It can include a request that failed during extraction. The tasks from that computer stay in your timeline and can be removed individually. An agent token has no expiration of its own. A password reset, account disable or deletion, or workspace removal or expiry ends the pairing.

On the computer, run `uv run smartnotice agent disconnect` to remove the local delivery state and its matching mailbox credential before connecting a different source. The command keeps the stream key and the service pairing. If you created a Gmail app password, revoke it in the Google account as well.

The operating system's credential store holds the Gmail address and app password, the stream key and the paired service address and token. The agent needs a supported system credential store. Its state file holds the source, connection ID, start date, finished-message hashes and confirmation digest. The Gmail credential is bound to that connection ID. If you switch Gmail connections through a different state file, the older state asks you to disconnect and connect again. Reconnect state created by the preview version before running uploads. The default file is `smartnotice/agent.json` under `LOCALAPPDATA`, then `XDG_STATE_HOME`, then `~/.local/state` if neither variable is set. Use `agent --state <path>` before the subcommand to select another state file. Run one agent per state file.

## Run with Docker

```powershell
docker compose up --build
```

The [image](../Dockerfile) runs one Uvicorn process and its two model processes as an unprivileged user and contains only the installed package. Its base images are pinned by digest. Compose binds localhost port 8000, keeps the filesystem read-only and limits memory, processes and log size. The memory limit of 512 MB suits the demo extractor; raise `mem_limit` before loading an extraction model. Check [service health](http://127.0.0.1:8000/health). Run `docker compose down` to stop it.

The process holds at most 64 demos in memory. The browser requests deletion when leaving the page. Idle demos end after 30 minutes, and a cleanup task runs every 30 seconds. Restarting the service clears all demos and keeps accounts and their timelines. Compose keeps the databases in the `saved-workspaces` volume; `docker compose down -v` deletes them. Keep a single Uvicorn process, because all logins of one account share a timeline in memory.

## Prepare a public deployment

Anyone who can reach the service can open a demo and, with a data key file, register. The [team decisions](system-design-2026-12-22.md#settle-the-team-decisions) cover the host and the stored data. [Issue #11](https://github.com/NgTHung/smartnotice/issues/11) tracks the deployment. The image reads these variables in addition to the [school notice settings](#show-school-notices) and the [registration settings](#control-registration):

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8000` | Port inside the container. Compose does not pass it. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Comma-separated addresses or networks of the proxies in front of the service |
| `SMARTNOTICE_DATABASE` | `/data/smartnotice.sqlite3` | File for [accounts and their encrypted data](#protect-stored-account-data) |
| `SMARTNOTICE_DATA_KEY_FILE` | empty | Data key file. Accounts are off without it. |
| `SMARTNOTICE_API_REFERENCE` | `0` | `1` serves the Swagger and ReDoc pages. Keep `0` in a public deployment. |
| `SMARTNOTICE_CLIENT_SESSIONS` | `32` | Open demos allowed per client address, from 1 to 64 |
| `SMARTNOTICE_CLIENT_STARTS` | `600` | Demos that one client address can start in an hour, from 1 to 10000 |
| `SMARTNOTICE_DEMO_SUBMISSIONS` | `120` | Notices extracted for all demos of one client address in an hour, from 1 to 10000 |
| `SMARTNOTICE_DEMO_PENDING` | `8` | Demo notices of one client address in progress at the same time, from 1 to 16 |
| `SMARTNOTICE_EXTRACTION_TIMEOUT` | `120` | Seconds before the service stops an extraction, from 1 to 600 |
| `SMARTNOTICE_APPLICABILITY_MODEL` | empty | Directory of the [applicability model](#load-the-applicability-model). Empty uses the demo rules. |
| `SMARTNOTICE_CHECKLIST_MODEL` and related | empty | Provider of [requirement checklists](#configure-the-provider) |
| `SMARTNOTICE_STORE` | `/data/workspaces.sqlite3` | File with [timelines saved under a key](#move-a-timeline-saved-under-a-key) by earlier versions |

Put the service behind a proxy that terminates TLS, and publish no other route to it. Name the exact address of the proxy in `FORWARDED_ALLOW_IPS`, for example `10.0.0.5`. Otherwise every visitor has the address of the proxy and shares one limit; the log then warns that the client address is private. Do not use `*` or a network that can contain clients, such as a campus range. A client with a trusted address can write any address into `X-Forwarded-For` and avoid the limits.

Each opened or restarted demo counts as a start, so 600 starts an hour allow 30 people behind one router 20 each. A refused start returns `rate_limited`. Starts that fail do not count. People behind one router share an address, and IPv6 addresses count per /64 network. These limits keep one address from taking all demos. A demo notice counts when it reaches the extractor, even if the extraction then fails, except when the service answers `busy`. A repeated notice is not extracted and does not count, so a watcher can send its folder again at every poll. All demos together have at most 16 notices in progress and one in extraction, which leaves a model process to signed-in users. Notices that a signed-in user adds in the dashboard have no hourly limit, except for the [shared limits of the BamiBERT Space](#connect-mail-from-your-computer). Mail uploads are limited to 120 per account in a rolling hour across all its computers. The demo limits do not stop an attacker with many addresses.

Uvicorn accepts 200 connections at a time and answers further ones with a plain-text 503 that has no `code`. Idle connections count too, so one client could block every request, including the health check. The proxy must limit the connections per address and close idle ones. On a stop signal, it waits up to five seconds for running requests, then up to five for the school feed. Allow at least 15 seconds before the host kills the container.

Every response forbids caching, content type guessing and referrers. The content security policy lets pages load files from the service only and blocks embedding in other sites. The Swagger and ReDoc pages have no such policy, because they load scripts from a CDN. They share an origin with the dashboard, so a compromised script could read the login token saved in the browser tab. Both pages are therefore off unless `SMARTNOTICE_API_REFERENCE=1`. The schema at `/openapi.json` stays available.

Some hosts have no persistent disk. Accounts, timelines and calendar links then disappear with the container. Automatic redaction leaves human privacy review outstanding.
