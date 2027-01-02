# Application design, 2026-12-22

A student should find every academic task that applies to them in one timeline, whether the notice came from a school website or their own mail. The tracker already extracts tasks and follows changes, but its data belongs to temporary sessions and its sources do not reach a common timeline. This design tells the team how accounts, notice sources, extraction, timelines and the mail agent fit together.

This is a dated plan. The sections below describe the target unless they say otherwise, and the [tracker guide](tracker.md) describes what the code does. The team agreed to this design on 2026-12-23. The [team decisions](#settle-the-team-decisions) below list the choices and the checks that remain.

## Set the goals

- One account owns one profile, one timeline and one calendar on every device.
- School notices, mail and pasted text pass through the same processing steps.
- Subscribers share one extraction result per school notice revision and extractor version.
- One unusable notice never blocks unrelated notices.
- Raw mail and mailbox credentials stay on the student's computer when the mail agent is used.

The following are outside this design: a native application, server access to a mailbox, end-to-end encryption, sending mail, several service processes, and use of application data for training or annotation.

The design fails even if every feature works when a student cannot tell why a task appeared, when an account can read another account's mail, or when the service stores mail that the student did not choose to connect.

## Review the present limits

These observations come from the code on `main` on 2026-12-23, after [#36](https://github.com/NgTHung/smartnotice/pull/36) and [#39](https://github.com/NgTHung/smartnotice/pull/39).

| Observation | Effect |
|---|---|
| [`Accounts.owner`](../src/app/accounts.py) returns the username behind a login, but the API uses it only to limit open sessions. | No timeline, profile or calendar belongs to an account. |
| A client handles a login token, a session token and a workspace key. | Anyone with the workspace key opens the workspace, and an unsaved workspace ends after 30 idle minutes. |
| [`WebFeed`](../src/app/web_feed.py) keeps notices in memory, and the service lists their titles without creating tasks. | School notices never reach a timeline. |
| [`tools/watch.py`](../tools/watch.py) has a second web poller and sends mail to one session. | Two components read web pages with different rules. |
| The mail watcher rereads its folder on every poll and stops at the first rejected message. | One message without a task blocks all later messages. |
| `POST /v1/notices` extracts within the request, and a workspace accepts one notice at a time. | Clients must wait, retry and keep the order themselves. |
| A workspace ends at 60 tasks, 300 snapshots or 300 changes. | A long-lived account would reach a limit that asks for a new session. |
| `extract_demo` reads only the pipe-delimited demo format. | Real notices need a packaged extraction model. |

`Timeline`, the extraction contract, `WebFeed`, the calendar output and password handling remain. The work replaces the layer that connects them.

## Compare the approaches

| Approach | Advantage | Cost |
|---|---|---|
| Link workspace keys to accounts | Smallest change | Keeps three secrets, separate sources and extraction inside requests |
| Account-owned workspaces with a shared notice queue | One identity and one path for every source | Replaces the session layer and the storage schema |
| Process everything on the student's computer | The server never sees mail text | The model, updates and calendar must run on every computer, so a web application no longer fits |

The project owner chose the second approach. Students run the mail agent themselves and trust the service with redacted text.

The project owner also chose a local mail agent. A forwarding address needs a domain and an inbound mail service. Server access to mailboxes would work while the student's computer is off, but the service would hold credentials for every connected mailbox.

## Follow a notice through the system

1. A source delivers a notice. `WebFeed` supplies school notices, the mail agent supplies redacted mail, and the dashboard supplies pasted text, an `.eml` upload or a supported URL.
2. The service applies its privacy filter and stores the prepared text in the queue. It answers the client without waiting for extraction.
3. A worker extracts and validates the notice. All subscribers share the result for that school notice revision.
4. The service delivers the result to each recipient: the owner of a private notice or every subscriber of a school source.
5. The recipient's `Timeline` creates or revises tasks and assesses them against that account's profile.
6. The dashboard and the calendar show the result. The dashboard includes its evidence.

| Component | Responsibility | Starting point |
|---|---|---|
| Accounts | Passwords, logins, agent tokens, deletion | [`accounts.py`](../src/app/accounts.py) |
| Store | One SQLite database, encryption, retention | [`store.py`](../src/app/store.py) |
| Notice queue | Notice states, retries, deliveries | New module in `src/app/` |
| School sources | Poll listings and enqueue changed notices | [`web_feed.py`](../src/app/web_feed.py) |
| Timeline | Task identity, revisions, user decisions | [`timeline.py`](../src/app/timeline.py) |
| API and dashboard | Authorize requests and present data | [`api.py`](../src/app/api.py), [`static/`](../src/app/static/) |
| Mail agent | Read, redact and upload chosen mail | New package `src/agent/` |

One service process owns the database, queue and school polling schedule. Two worker threads each supervise a separate model process on the same machine. Only the service writes results. It can stop a hung model without interrupting the other worker or the API.

## Give data an owner

Every private row carries an account ID, and every query filters by it. The ID is random and never reused. A username cannot serve this purpose, because an account created later under the same name would inherit the old data.

An account has one workspace: the profile, the timeline and the calendar link. The service creates it after the user accepts a storage notice at first login. The notice states what is stored, for how long and how to delete it. The service records the version and time of that acceptance. Without it, the account can use only the demo.

| Credential | Holder | Allows | Ends |
|---|---|---|---|
| Login token | Dashboard | All routes of one account | After 12 hours, on logout or on an account change |
| Agent token | Mail agent | Uploading mail and checking its own connection | On password reset, revocation or account deletion |
| Calendar path | Calendar app | Reading task names, dates and status | On replacement or deletion |
| Demo token | Demo visitor | One temporary workspace | After 30 idle minutes |

The dashboard keeps the login token in `sessionStorage`, so closing the tab ends its use there. Requests carry it in the `Authorization` header. Browsers do not attach that header on their own, which prevents cross-site requests from using the login. The database holds only hashes of login and agent tokens.

Visitors register in the dashboard, and operators can add accounts and reset passwords with the CLI. The project owner chose open registration on 2026-12-30; before that, only operators created accounts. `SMARTNOTICE_REGISTRATION=0` closes registration, and limits per client address and for the whole service bound new accounts. Before a reset, the CLI lists paired agents by label and last upload time. Someone with the old password could have paired an unknown agent. The reset ends all logins, revokes every agent token and invalidates unused pairing codes in the same transaction. The student pairs trusted devices again. The CLI and settings page also allow individual revocation, and disabling an account blocks its agents.

### Limit the public demo

A demo token opens a temporary workspace in memory. Expiry discards its data and cancels pending work. The demo shares the extractor with signed-in users, so limits apply across all tokens from the same client address. `POST /v1/demo` keeps the session limits from [#39](https://github.com/NgTHung/smartnotice/pull/39) when it replaces session creation.

| Resource | Per client address | Across the service |
|---|---|---|
| Open demo workspaces | 32 by default, set by `SMARTNOTICE_CLIENT_SESSIONS` | 64 |
| New demo workspaces | 600 per rolling hour by default, set by `SMARTNOTICE_CLIENT_STARTS` | Subject to the open workspace limit |
| Extracted demo notices including manual retries | 120 per rolling hour by default, set by `SMARTNOTICE_DEMO_SUBMISSIONS` | At most one running extraction |
| Unfinished demo notices, including delayed retries | 8 by default, set by `SMARTNOTICE_DEMO_PENDING` | 16 |

Count IPv6 addresses by /64 and trust forwarded addresses only from the configured proxy. Check limits before accepting work. Return HTTP 429 with `Retry-After` on refusal. Opening a new workspace does not reset the hourly counts. People behind one router share an address. The submission default allows a class of 30 four notices each per hour. Step 2 adds the two `SMARTNOTICE_DEMO_` settings, so the operator can raise the limits before a demonstration. Their defaults are starting values. Check them with the selected model on the deployment host.

## Store application data

One SQLite file replaces the separate account and workspace files. Foreign keys then delete all private rows with their account in one transaction.

| Table | Content |
|---|---|
| `accounts` | ID, username, password hash, creation time, last login, disabled state |
| `logins`, `agents`, `pairing_codes` | Hashed secret, account ID, times; an agent also has a label and its last upload time |
| `workspaces` | Account ID, encrypted timeline snapshot, calendar token, storage notice version, acceptance time |
| `subscriptions` | Account ID and school source ID |
| `school_pages` | Source ID, page URL, listing status, latest revision and hash of the redacted title and prepared text |
| `notices` | Origin, owner of a private notice, stream, revision, title and link of a school notice, prepared text, keyed content hash, reference date |
| `extraction_runs` | Notice ID, extractor ID, state, attempt count, deadline, next retry time, failure code |
| `extractions` | Notice ID, extractor ID, validated annotation |
| `deliveries` | Notice ID, account ID, order, state |

`Snapshot` remains the stored form of a timeline. The `notices` and `deliveries` tables take over the replay check from its `seen` list.

### Encrypt private content

The service encrypts workspace snapshots, private notice text and private annotations with AES-256-GCM from the `cryptography` package. The row ID is authenticated with the ciphertext, so content moved to another row fails to decrypt. A keyed hash of the prepared text detects duplicates without letting a database reader test guessed texts. The calendar token is stored as a hash for lookup and in encrypted form for display.

`SMARTNOTICE_DATA_KEY_FILE` names the key file. The key stays outside the database and its backups. Each row names its key so the operator can rotate keys. A lost key makes the private data unreadable, so the operator needs a separate backup of it.

The key file also enables accounts:

| Key file setting | Database | Behavior |
|---|---|---|
| Not set | No accounts | The service offers only the demo. Login returns `storage_unavailable`, and the CLI refuses to create an account. |
| Not set | Contains accounts | The service refuses to start, so a missing setting cannot hide stored accounts. |
| Set, but the file is missing or invalid | Any | The service refuses to start. |
| Set and valid | Any | Accounts and the demo are available. |

The local quick start needs no key file, because it runs the demo.

This protects a stolen database or backup. It does not protect against the operator or an attacker who controls the running service, because extraction needs readable text. Usernames, times, states and school notices are not encrypted.

### Limit retention

| Data | Kept until |
|---|---|
| Raw `.eml` upload | The request ends; it is processed in memory only |
| Private text in the queue | The result reaches the timeline, or 30 days after a failed extraction |
| Private queue record without text | 90 days, to detect repeated uploads and show recent results |
| Task and its history | 90 days after its last date, or after its last change when it has no date |
| School notice text | 90 days after it leaves the listing |
| Workspace | The user deletes it, or 180 days pass without a login |

A task keeps the full prepared text of its current notice as evidence, so that text lives as long as the task. An agent upload does not count as a login, because an abandoned computer could otherwise extend storage forever. Users can delete their workspace or account at any time. The implementation of 2026-12-30 counts the 90 days of a dated task from its last date or its last change, whichever is later. Otherwise a notice that states an old date would disappear on the day it is added.

In the 30 days before workspace deletion, the agent's regular connection check and `status` show the deletion date and ask the student to log in. The subscribed calendar shows a single reminder with the same date, even when there are no tasks. Logging in moves the deadline and clears the warning. Calendar refreshes and agent checks never extend retention. Deleting the workspace also revokes the calendar link and agent tokens.

A workspace holds up to 500 tasks. When it is full, deliveries wait in the state `workspace_full` and the dashboard asks the user to remove tasks. A waiting private delivery keeps its text and annotation, because the task needs them as evidence. Change numbers come from a stored counter, so removing old history never reuses a number. A client whose last number precedes the retained history reloads the timeline.

## Process notices in the queue

| State | Meaning | Shown to the user |
|---|---|---|
| `queued` | Waiting for a worker or a retry | Processing |
| `extracting` | A worker is running the model | Processing |
| `done` | Tasks were extracted | Link to the tasks |
| `no_tasks` | The extractor found no tasks | No task found |
| `failed` | The notice was rejected, or retries ran out | Reason and a retry button for private notices with retained text |

Before starting the model, the service records the attempt number and deadline. Allow 120 seconds per attempt initially. On timeout the supervisor stops and replaces the model process, records `extraction_timeout` and releases the worker. Only the current attempt may commit a result. Check the deadline against model startup and inference times on the chosen host.

Timeouts, interrupted attempts found at startup and temporary model failures share a retry budget. Retry after 1, 5 and 30 minutes, then mark the fourth unsuccessful attempt `failed`. A restart preserves the count and scheduled retry time. Invalid model output, oversized text and unsupported input fail at once. Workers take signed-in users' private notices before school notices and apply the [demo limits](#limit-the-public-demo) separately.

Notices in one stream run in arrival order. A pending retry holds back only its own stream. After failure, later notices continue. Users can retry a private notice while its text remains available. Late mail follows the existing reference-date rule in `Timeline`.

An account can have 200 private notices waiting. Further uploads receive `queue_full` with `Retry-After`. The same prepared text and reference date from one account count as one notice, including when two computers upload them.

Extraction and applicability stay separate. The annotation of a school notice contains no profile data and can be shared. Each profile change reassesses that account's tasks without another extraction. Changing the extractor leaves private notices, successful results and user corrections alone.

The extractor for private notices can run on the service machine or in the team's private Hugging Face Space, which [#41](https://github.com/NgTHung/smartnotice/pull/41) connects for pasted web text. The project owner confirmed on 2027-01-01 that mail may go to this Space for task extraction. This replaces the earlier rule that kept private notices on the service machine.

The service sends only the prepared, redacted text and the reference date. It does not send raw MIME bytes, header identities, attachments, consent references, profiles, answers or usernames. Redaction can miss a personal detail, and Hugging Face then receives it.

The storage notice in the dashboard does not name Hugging Face. The change that sends mail there must add this to the notice and raise `TERMS_VERSION` in [`workspaces.py`](../src/app/workspaces.py). A higher version alone does not ask users who already have a timeline, so that change must also show them the new notice before it sends their mail.

## Connect school sources

The operator enables sources, and each user subscribes to the ones they want. `WebFeed` keeps its robots rules, request spacing and failure states. Its in-memory revision starts over after a restart. SQLite owns the revision used for extraction and delivery.

For each source and page URL, compare the hash of the redacted title and prepared text with the latest stored hash in one transaction. The first revision is 1. A change increments the stored number and enqueues the new revision in that transaction. An unchanged page keeps its number, even after a restart. Keep the counter when old text expires. Before applying any result, including a delayed delivery, check that the revision is still current. A late result for revision 3 cannot overwrite revision 4.

### Recover notices after an extractor change

On each successful poll, check the latest revision of each listed page, including unchanged pages. If the previous extractor returned `failed` or `no_tasks` and the active extractor ID has changed, enqueue that same revision once for the new ID. A unique pair of notice ID and extractor ID in `extraction_runs` prevents duplicate jobs on repeated polls or restarts. Retries update that row. Skip superseded revisions, unlisted pages and revisions with a successful task extraction.

For example, a page rejected by `extract_demo` can produce tasks after the first model is installed, even if the school never edits it. Deliver the validated result to current subscribers.

### Deliver to subscribers

A new subscription delivers the notices currently held for that source. Unsubscribing stops later deliveries and keeps existing tasks. A page that disappears does not cancel its tasks.

Publication dates from these pages are unverified, so they do not become reference dates. A deadline without a year stays unresolved and the user can correct it. The task links to the original page.

The dashboard accepts a URL only when it belongs to an enabled source, and reads it with that source's adapter. Fetching arbitrary addresses would let a user direct the server at internal machines and would bypass the reviewed selectors. For other pages, the user pastes the text. A submitted URL follows the same robots rules and request spacing as the poller, and its notice belongs to the workspace that submitted it.

## Read mail on the student's computer

Status, 2027-01-02. The mail agent implements folder and Gmail connections, pairing, preview and upload. Uploads wait for extraction in the request. See the [tracker guide](tracker.md#connect-mail-from-your-computer) for the implemented workflow and the [upload design](superpowers/specs/2027-01-01-agent-upload-design.md) for the scope of this change.

The mail agent is part of the `smartnotice` package. It reads one chosen folder or label, removes identifiers and uploads the remaining text. These are the planned commands:

```text
smartnotice agent pair https://tracker.example.invalid
smartnotice agent connect folder path/to/school-mail
smartnotice agent preview
smartnotice agent run
```

`connect` also accepts `gmail` and `microsoft`, and `status` and `disconnect` complete the set.

1. The user creates a mail folder, for example `SmartNotice`, and a filter that moves school mail into it.
2. The dashboard shows a pairing code that works once within ten minutes.
3. `pair` exchanges the code for an agent token.
4. `connect` signs in to the mailbox and selects the folder. It offers messages from the last 30 days.
5. `preview` prints the redacted text that would leave the computer. The first `run` requires this preview and a confirmation.
6. `run` checks the folder every five minutes, uploads the oldest message first and records it as finished after the service accepts it.

The agent uses the existing [MIME parser](../src/parsers/email.py) and [privacy filter](../src/preprocessing/privacy.py). An upload contains only:

- the redacted text and the number of replacements
- the date from the mail header
- the stream ID and parser warnings
- the filter version

Header fields for sender, recipients and subject, attachments and raw bytes are not sent. The stream ID is a keyed hash of the thread root. Its key stays on the computer, so the service cannot match a thread to a known message ID. A second computer has another key and creates separate streams, which can produce duplicate tasks after a revision. The agent instructions recommend one computer per mailbox.

The service filters the text again before storing it. This catches patterns that an older agent misses. The service rejects an agent below its minimum filter version with `agent_outdated`. Neither pass finds every identifier, so `privacy_review_required` stays true.

### Choose a mail connector

| Connector | Access | Condition |
|---|---|---|
| Folder of `.eml` files | Local files | None |
| Google Workspace or Gmail | IMAP with an app password | 2-Step Verification is on, and the account [offers app passwords](https://support.google.com/accounts/answer/185833?hl=en) |
| Microsoft 365 | Microsoft Graph with the delegated `Mail.Read` permission | The school's tenant policy permits access and the agent obtains consent |

Google lists work and school accounts among the reasons why app passwords can be missing. The alternative is a Google OAuth application. While it is in testing, it is [limited to 100 listed users and consent ends after seven days](https://support.google.com/cloud/answer/15549945?hl=en). An app password opens the whole mailbox, and the agent alone enforces the folder choice.

Exchange Online [removed Basic authentication for IMAP](https://learn.microsoft.com/en-us/exchange/clients-and-mobile-in-exchange-online/deprecation-of-basic-authentication-exchange-online). The Microsoft connector uses Graph and signs in through the system browser without an application secret.

Microsoft Graph lists [delegated `Mail.Read`](https://learn.microsoft.com/en-us/graph/permissions-reference#mailread) as eligible for user consent. The [Microsoft-managed setting](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/manage-app-consent-policies#microsoft-recommended-user-consent-policy), the default for new tenants, excludes it from user consent. Check the school's policy and ask its administrator about access if consent is blocked. Students can use the `.eml` folder when access is unavailable.

All connectors read without marking messages as read, moving them or deleting them. The agent accepts messages up to 25 MiB, because an attachment can exceed the present limit although the text is short.

### Protect the agent

The mailbox credential, the agent token and the stream key live in the operating system's credential store. The agent stops when no such store exists instead of writing secrets to a file. Its state file holds the folder, the last processed position and hashed message IDs.

The agent requires HTTPS with a valid certificate, except for a service on the same computer. Its log contains counts and failure codes, never message text or addresses.

| Event | Behavior |
|---|---|
| The computer is off | Mail waits in the folder and arrives in the timeline later. |
| The service is unavailable or the queue is full | The agent repeats the upload and keeps the order. |
| The message cannot be read, or the service rejects its content | The agent records a failure code and continues with the next message. |
| The agent token is revoked | The agent stops and asks the user to pair again. |
| The computer is stolen | The user revokes the agent in the dashboard and the mailbox credential at the provider. |

Disconnecting an agent in the dashboard offers to delete its data. This removes every task with evidence or history from that agent, including tasks merged with a school notice. The service then delivers the school notice again, and the dialog warns that corrections on those tasks are lost.

## Change the API and dashboard

Removing sessions breaks existing clients. The dashboard and the watcher are the only clients in this repository, so the routes keep the `/v1` path and the API version becomes 2.0.0.

| Route | Behavior |
|---|---|
| `GET /v1/auth` | Report whether accounts and registration are available |
| `POST /v1/auth/register` | Create an account and return a login |
| `POST /v1/auth/login`, `POST /v1/auth/logout` | Return or end a login; the login token authorizes the other routes |
| `GET /v1/me`, `DELETE /v1/me` | Return the account; delete it after the password is entered again |
| `PUT /v1/workspace`, `DELETE /v1/workspace` | Accept the storage notice; delete all stored content and keep the account |
| `POST /v1/workspace/import` | Move a workspace saved under an old key |
| `POST /v1/demo`, `DELETE /v1/demo` | Return a temporary token under the [demo limits](#limit-the-public-demo); end a demo |
| `POST /v1/notices` | Accept text, an `.eml` file or the URL of a page from an enabled source; from step 3, return 202 with the notice ID and state |
| `GET /v1/notices`, `POST /v1/notices/{id}/retry`, `DELETE /v1/notices/{id}` | List private notices, retry a failure or remove a record |
| `GET /v1/sources`, `PUT` and `DELETE /v1/subscriptions/{source_id}` | List sources, which stays public, and change subscriptions |
| `POST /v1/agents/pairing-codes`, `POST /v1/agents` | Create a pairing code; exchange it for an agent token |
| `GET /v1/agents`, `DELETE /v1/agents/{id}` | List or revoke agents, optionally with their data |
| `GET /v1/agent/status` | Check the calling agent's connection and return the workspace expiry warning when due |
| `POST /v1/agent/notices` | Accept redacted mail from an agent token |
| `GET /v1/sources/{source_id}/notices` | List public notice titles and links, as today |
| Timeline, event, profile and calendar routes | Keep their behavior and use the account's workspace |

`POST /v1/sessions`, `DELETE /v1/session`, the workspace key and `SMARTNOTICE_REQUIRE_LOGIN` are removed. The watcher CLI changes to a [login token](#move-existing-data) in the same step. Another account's object returns 404, which does not reveal that it exists.

The dashboard has these views:

| View | Purpose |
|---|---|
| Login | Register, sign in or open the demo |
| Timeline | Review tasks, evidence, changes and merge suggestions |
| Notices | See the state of each submission, retry it or add a notice |
| School sources | Subscribe and check whether a source is reachable |
| Settings | Edit the profile, connect mail, manage the calendar and delete data |

The dashboard asks for new changes every 30 seconds while it is visible. A task names its source, so the user can tell a school notice from mail. When mail and a school page describe one event with similar wording, the existing merge suggestion asks the user to join them.

## Review the remaining risks

| Threat | Control | Remaining risk |
|---|---|---|
| Network interception | HTTPS at a reverse proxy and in the agent | The proxy handles readable text and belongs to the trusted service |
| Stolen database or backup | Encryption with a separate key | Usernames, times and states are readable |
| Compromised service or dishonest operator | Agent redaction limits what arrives | Redacted text and profiles are readable |
| Stolen agent token | Access limited to uploads and connection status, revocation on password reset | False notices can appear until revocation |
| Missed identifiers | Two filter passes and a preview | Unusual names and personal circumstances can pass |
| Exposure at the extraction provider | [Only redacted text and the reference date are sent](#process-notices-in-the-queue) | Hugging Face can read that text, including identifiers that the filter missed |
| Malicious notice text | Escaped output and validated model results | A false notice can still state a false deadline |
| Login guessing | Limits per username and client address, and proxy limits | Someone who knows a username can pause its login |

Redacted text remains linked to an account and is not anonymous. Logs contain no notice text, usernames or tokens.

Application mail is separate from the research corpus. Accepting the storage notice permits the service to process the user's notices. It does not permit collection, annotation or training. A message enters the corpus only through the [collection protocol](collection.md) with its own consent reference.

## Move existing data

The account schema from #36 can change without a migration if step 1 lands before the first deployment. Saved workspaces can exist from earlier versions. After login, a user with an empty workspace can enter an old key once. The service moves the profile, tasks and calendar path to the account and deletes the old row. The import route and the old file are removed 90 days after the release, when every old workspace has expired.

Step 2 removes the session token and workspace key that `tools/watch.py` uses, so the same step changes its hidden prompt to a login token. It stops when the login ends after 12 hours, and the user starts it with a new token. It still sends only to a service on the same computer, because it uploads raw mail. School subscriptions replace its web poller in step 4. The agent replaces its mail folder in step 5, which then removes the script.

## Build in steps

The course target is steps 1 and 2 plus the public deployment, following the [team decisions](#settle-the-team-decisions). Steps 3 to 7 are extensions. In the course submission, users paste text, upload an `.eml` file or enter a supported URL. The watcher CLI can poll a folder or page on the service machine. School notices create no tasks on their own, and automatic mail from other computers waits for the agent.

Before step 3, submissions run within the request. Step 2 moves extraction into the two supervised model processes, because the service cannot stop a call that runs in its own process. It also applies the [demo limits](#limit-the-public-demo) and the [extraction timeout](#process-notices-in-the-queue), so both are in place for the first public deployment. A timeout returns 503 with `extraction_timeout`, and the user can submit the notice again. A submission that finds no free process returns `busy`. Step 3 adds the queue, scheduled retries and the 202 response.

[#10](https://github.com/NgTHung/smartnotice/issues/10) requires the selected models behind FastAPI for text, `.eml` and supported URLs. Verify highlights, confidence, editing, confirmation, `UNCLEAR` and calendar export at the public URL for [#11](https://github.com/NgTHung/smartnotice/issues/11). The synthetic demo alone cannot establish that the models work there.

Each step leaves the application usable and updates the tracker guide.

| Step | Result | Done when |
|---|---|---|
| 1. Account storage | One encrypted database with account-owned workspaces | Tests show that one account cannot read or change another account's data, and that deletion removes every private row. The local quick start runs the demo without a key file. |
| 2. Account API and dashboard | Login, storage notice, demo, URL input, supervised model processes, watcher login and import of old workspaces | A timeline survives a restart and opens on a second device. Opening new demo tokens cannot bypass address limits. A hung model times out and is replaced while the API and the other process continue. Demo traffic cannot occupy both processes. A URL from an enabled source creates a task, and any other URL is refused. The watcher CLI submits with a login token. |
| 3. Notice queue | Submissions return at once and show their state | After a timeout, the notice waits for its retry while another stream progresses. A restart preserves the retry budget. Queued demo notices cannot occupy both workers. |
| 4. School subscriptions | School notices create tasks for subscribers | Two profiles receive different assessments from one extraction. A change after restart advances revision 3 to 4. A new extractor recovers listed failures and empty results once without changing existing tasks. |
| 5. Mail agent with `.eml` folder | Pairing, preview, redaction and upload | An inspected upload contains no header identity, raw bytes or attachment. The agent warns before expiry and cannot upload after a password reset. |
| 6. Google connector | Mail from one label | A real Workspace account completes a login and an upload |
| 7. Microsoft connector | Mail from one folder | A real school account obtains delegated access under its tenant policy and completes an upload |

Step 1 builds on the accounts from [#36](https://github.com/NgTHung/smartnotice/pull/36). Step 4 extends the source routes from [#35](https://github.com/NgTHung/smartnotice/pull/35). Steps 6 and 7 depend on the schools and must not delay the course deployment.

Model selection and evaluation run in parallel through issues [#5](https://github.com/NgTHung/smartnotice/issues/5) to [#8](https://github.com/NgTHung/smartnotice/issues/8). Steps 4 to 7 can use synthetic notices for tests. Ordinary prose needs a packaged extractor. [School notices rejected before installation](#recover-notices-after-an-extractor-change) get another attempt while listed.

Automated tests use synthetic notices, mocked HTTP and a fake mail server. A test with a real mailbox needs its owner's consent, and its content stays out of the repository.

## Settle the team decisions

On 2026-12-23 the team agreed to follow the solutions proposed in this design. The project owner plans to host the service on their own server. The [course brief](reference/ml-project-3.pdf) asks for deployment on a public cloud platform (Bước 7), so ask the instructor whether a public URL on this server meets it. The server and each school's mail policy also need the checks below. Record the deployment checks in [#11](https://github.com/NgTHung/smartnotice/issues/11).

| Question | Agreed solution | Remaining work |
|---|---|---|
| May the service store notices, timelines and profiles after a session? The [course proposal](assignment.md#apply-the-proposal) and [issue #10](https://github.com/NgTHung/smartnotice/issues/10) exclude it. | Allow it after the user accepts the storage notice. Keep the demo temporary. | The mail watcher's owner updates issue #10 to match |
| Which host can run the service for [#11](https://github.com/NgTHung/smartnotice/issues/11)? | Self-host it on the project owner's server if the instructor accepts this. Otherwise choose a public cloud host. Either host needs an always-on service behind an HTTPS proxy, persistent disk for SQLite, a separate protected key file and enough memory for two model processes. Verify persistence across redeploys and measure peak memory with both processes active before the public deployment. | Before step 1, ask the instructor and check HTTPS, the disk and key storage. Measure memory in step 2. |
| May the course submission go without automatic school tasks and the mail agent? | Yes. Pasted text, `.eml` upload, supported URLs and the local watcher CLI cover the course target. | None |
| Does the public deployment need a login? | Require it for stored data and keep the demo open. | None |
| How long does an unused workspace or account stay? | Delete the workspace 180 days after the last login. Keep the account until its user or the operator deletes it. Delete a registration after 12 hours if it never accepts the storage notice. | None |
| Where does BamiBERT run for opted-in web imports? | On a team computer with a GPU, with the team's private Hugging Face Space as fallback. The project owner chose this on 2027-01-01. [Inference worker design](superpowers/specs/2027-01-01-inference-worker-design.md) | Verify both routes from the deployed service. |
| May school notices without human review reach the extractor? | Allow it for an extractor on the service machine, and label the tasks as unreviewed. On 2027-01-01, the project owner allowed the redacted text of a public school page to leave the service machine for either BamiBERT host when a user adds it with the checkbox selected. Mail stays excluded from both hosts on this path. [Tracker guide](tracker.md#add-a-school-page) | None |
| May mail go to the extraction model on Hugging Face? | Yes, as [redacted text with its reference date](#process-notices-in-the-queue). Confirmed by the project owner on 2027-01-01. | Name Hugging Face in the storage notice and ask existing users to accept it in the change that sends mail |
| Will each school allow Google app passwords or delegated `Mail.Read`? | Check each school's policy. Offer the `.eml` folder in the meantime. | The mail watcher's owner settles this before steps 6 and 7 |

The team assigns the new components. The [integration table](tracker.md#divide-integration-work) lists the owners of the existing ones.
