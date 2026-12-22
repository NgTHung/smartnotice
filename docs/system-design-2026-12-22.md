# Application design, 2026-12-22

A student should find every academic task that applies to them in one timeline, whether the notice came from a school website or their own mail. The tracker already extracts tasks and follows changes, but its data belongs to temporary sessions and its sources do not reach a common timeline. This design tells the team how accounts, notice sources, extraction, timelines and the mail agent fit together.

This is a dated plan. The sections below describe the target unless they say otherwise, and the [tracker guide](tracker.md) describes what the code does. Each implementation step updates that guide. Merging this document approves the design, except for the open points in [Settle the team decisions](#settle-the-team-decisions).

## Set the goals

- One account owns one profile, one timeline and one calendar on every device.
- School notices, mail and pasted text pass through the same processing steps.
- A school notice is extracted once and then assessed for each subscriber.
- One unusable notice never blocks unrelated notices.
- Raw mail and mailbox credentials stay on the student's computer when the mail agent is used.

The following are outside this design: a native application, server access to a mailbox, end-to-end encryption, sending mail, several service processes, and use of application data for training or annotation.

The design fails even if every feature works when a student cannot tell why a task appeared, when an account can read another account's mail, or when the service stores mail that the student did not choose to connect.

## Review the present limits

These observations come from the code on `feat/backend-auth` on 2026-12-22.

| Observation | Effect |
|---|---|
| [`Accounts.active`](../src/app/accounts.py) returns only whether a login is valid. | The API does not know who sends a request, so data cannot belong to an account. |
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
3. A worker extracts and validates the notice. A school notice revision is extracted once for all subscribers.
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

The service remains one process with one database file. Workers and pollers are threads in that process. Several processes would need a shared queue and shared request spacing for school sites, which a course deployment does not justify.

## Give data an owner

Every private row carries an account ID, and every query filters by it. The ID is random and never reused. A username cannot serve this purpose, because an account created later under the same name would inherit the old data.

An account has one workspace: the profile, the timeline and the calendar link. The service creates it after the user accepts a storage notice at first login. The notice states what is stored, for how long and how to delete it. The service records the version and time of that acceptance. Without it, the account can use only the demo.

| Credential | Holder | Allows | Ends |
|---|---|---|---|
| Login token | Dashboard | All routes of one account | After 12 hours, on logout or on an account change |
| Agent token | Mail agent | Uploading mail and checking its own connection | On revocation or account deletion |
| Calendar path | Calendar app | Reading task names, dates and status | On replacement or deletion |
| Demo token | Demo visitor | One temporary workspace | After 30 idle minutes |

The dashboard keeps the login token in `sessionStorage`, so closing the tab ends its use there. Requests carry it in the `Authorization` header. Browsers do not attach that header on their own, which prevents cross-site requests from using the login. The database holds only hashes of login and agent tokens.

Operators continue to create accounts and reset passwords with the CLI. An agent token stays valid after a password reset, so a reset does not disconnect mail. The CLI and the settings page can revoke agents separately, and disabling an account blocks its agents.

The demo uses the same routes, queue and timeline over an in-memory database with a temporary account. This avoids a second implementation and stores nothing after the visit.

## Store application data

One SQLite file replaces the separate account and workspace files. Foreign keys then delete all private rows with their account in one transaction.

| Table | Content |
|---|---|
| `accounts` | ID, username, password hash, creation time, last login, disabled state |
| `logins`, `agents`, `pairing_codes` | Hashed secret, account ID, times; an agent also has a label and its last upload time |
| `workspaces` | Account ID, encrypted timeline snapshot, calendar token, storage notice version, acceptance time |
| `subscriptions` | Account ID and school source ID |
| `notices` | Origin, owner of a private notice, stream, revision, title and link of a school notice, prepared text, keyed content hash, reference date, state, failure code |
| `extractions` | Notice ID, extractor ID, validated annotation |
| `deliveries` | Notice ID, account ID, order, state |

`Snapshot` remains the stored form of a timeline. The `notices` and `deliveries` tables take over the replay check from its `seen` list.

### Encrypt private content

The service encrypts workspace snapshots, private notice text and private annotations with AES-256-GCM from the `cryptography` package. The row ID is authenticated with the ciphertext, so content moved to another row fails to decrypt. A keyed hash of the prepared text detects duplicates without letting a database reader test guessed texts. The calendar token is stored as a hash for lookup and in encrypted form for display.

`SMARTNOTICE_DATA_KEY_FILE` names the key file. The key stays outside the database and its backups. Each row names its key so the operator can rotate keys. The service refuses to start with accounts and no key. A lost key makes the private data unreadable, so the operator needs a separate backup of it.

This protects a stolen database or backup. It does not protect against the operator or an attacker who controls the running service, because extraction needs readable text. Usernames, times, states and school notices are not encrypted.

### Limit retention

| Data | Kept until |
|---|---|
| Raw `.eml` upload | The request ends; it is processed in memory only |
| Private text in the queue | Processing succeeds, or 30 days after a failure |
| Private queue record without text | 90 days, to detect repeated uploads and show recent results |
| Task and its history | 90 days after its last date, or after its last change when it has no date |
| School notice text | 90 days after it leaves the listing |
| Workspace | The user deletes it, or 180 days pass without a login |

A task keeps the full prepared text of its current notice as evidence, so that text lives as long as the task. An agent upload does not count as a login, because an abandoned computer could otherwise extend storage forever. Users can delete their workspace or account at any time.

A workspace holds up to 500 tasks. When it is full, deliveries wait in the state `workspace_full` and the dashboard asks the user to remove tasks. Change numbers come from a stored counter, so removing old history never reuses a number. A client whose last number precedes the retained history reloads the timeline.

## Process notices in the queue

| State | Meaning | Shown to the user |
|---|---|---|
| `queued` | Waiting for a worker or a retry | Processing |
| `extracting` | A worker is running the model | Processing |
| `done` | Tasks were extracted | Link to the tasks |
| `no_tasks` | The notice was read and contains no task | No task found |
| `failed` | The notice was rejected, or retries ran out | Reason and a retry button |

A temporary model failure is retried after 1, 5 and 30 minutes. Invalid model output, oversized text and unsupported input fail at once. A restart returns interrupted notices to `queued`. Two workers run by default, and private notices go before school notices so that a first listing scan does not delay a student's upload.

Notices in one stream are processed in arrival order. A notice waiting for a retry holds back its own stream only. After it fails, later notices continue. A user can retry it, but an older revision of a web page cannot replace a newer one. Late mail follows the existing reference-date rule in `Timeline`.

An account can have 200 private notices waiting. Further uploads receive `queue_full` with `Retry-After`. The same prepared text and reference date from one account count as one notice, including when two computers upload them.

Extraction and applicability stay separate. The annotation of a school notice contains no profile data and can be shared. Each profile change reassesses that account's tasks without another extraction. Installing a new extractor affects later notices only, so existing tasks and user corrections do not change without a new notice.

The extractor for private notices runs on the service machine. Sending private notices to an external model provider is outside this design, because the storage notice does not cover it.

## Connect school sources

The operator enables sources, and each user subscribes to the ones they want. `WebFeed` keeps its robots rules, request spacing and failure states. It enqueues a notice when the redacted title or the prepared text is new or changed, and the stored hash prevents repeated extraction after a restart.

A new subscription delivers the notices currently held for that source. Unsubscribing stops later deliveries and keeps existing tasks. A page that disappears does not cancel its tasks.

Publication dates from these pages are unverified, so they do not become reference dates. A deadline without a year stays unresolved and the user can correct it. The task links to the original page.

The dashboard accepts a URL only when it belongs to an enabled source, and reads it with that source's adapter. Fetching arbitrary addresses would let a user direct the server at internal machines and would bypass the reviewed selectors. For other pages, the user pastes the text.

## Read mail on the student's computer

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
| Microsoft 365 | Microsoft Graph with the delegated `Mail.Read` permission | The school approves the application |

Google lists work and school accounts among the reasons why app passwords can be missing. The alternative is a Google OAuth application. While it is in testing, it is [limited to 100 listed users and consent ends after seven days](https://support.google.com/cloud/answer/15549945?hl=en). An app password opens the whole mailbox, and the agent alone enforces the folder choice.

Exchange Online [does not accept passwords or app passwords for IMAP](https://learn.microsoft.com/en-us/exchange/clients-and-mobile-in-exchange-online/deprecation-of-basic-authentication-exchange-online). Microsoft's default policy [excludes `Mail.Read` from the permissions a user can approve](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/manage-app-consent-policies), so an administrator must approve the application under that policy. The agent signs in through the system browser and holds no application secret. Each school can use a different policy. Students whose school blocks access can use the `.eml` folder.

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
| `POST /v1/auth/login`, `POST /v1/auth/logout` | Return or end a login; the login token authorizes the other routes |
| `GET /v1/me`, `DELETE /v1/me` | Return the account; delete it after the password is entered again |
| `PUT /v1/workspace`, `DELETE /v1/workspace` | Accept the storage notice; delete all stored content and keep the account |
| `POST /v1/demo` | Return a demo token for a temporary workspace |
| `POST /v1/notices` | Accept a notice and return 202 with its ID and state |
| `GET /v1/notices`, `POST /v1/notices/{id}/retry`, `DELETE /v1/notices/{id}` | List private notices, retry a failure or remove a record |
| `GET /v1/sources`, `PUT` and `DELETE /v1/subscriptions/{source_id}` | List sources, which stays public, and change subscriptions |
| `POST /v1/agents/pairing-codes`, `POST /v1/agents` | Create a pairing code; exchange it for an agent token |
| `GET /v1/agents`, `DELETE /v1/agents/{id}` | List or revoke agents, optionally with their data |
| `POST /v1/agent/notices` | Accept redacted mail from an agent token |
| `GET /v1/sources/{source_id}/notices` | List public notice titles and links, as today |
| Timeline, event, profile and calendar routes | Keep their behavior and use the account's workspace |

`POST /v1/sessions`, `DELETE /v1/session`, the workspace key and `SMARTNOTICE_REQUIRE_LOGIN` are removed. Another account's object returns 404, which does not reveal that it exists.

The dashboard has these views:

| View | Purpose |
|---|---|
| Login | Sign in or open the demo |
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
| Stolen agent token | Upload-only access and revocation | False notices can appear until revocation |
| Missed identifiers | Two filter passes and a preview | Unusual names and personal circumstances can pass |
| Malicious notice text | Escaped output and validated model results | A false notice can still state a false deadline |
| Login guessing | Per-username limit and proxy limits | Someone who knows a username can pause its login |

Redacted text remains linked to an account and is not anonymous. Logs contain no notice text, usernames or tokens.

Application mail is separate from the research corpus. Accepting the storage notice permits the service to process the user's notices. It does not permit collection, annotation or training. A message enters the corpus only through the [collection protocol](collection.md) with its own consent reference.

## Move existing data

The accounts branch has not been merged, so its schema can change without a migration if step 1 lands before a deployment. Saved workspaces can exist from earlier versions. After login, a user with an empty workspace can enter an old key once. The service moves the profile, tasks and calendar path to the account and deletes the old row. The import route and the old file are removed 90 days after the release, when every old workspace has expired.

`tools/watch.py` is removed after the agent supports `.eml` folders. `WebFeed` replaces its web poller.

## Build in steps

Each step leaves the application usable and updates the tracker guide.

| Step | Result | Done when |
|---|---|---|
| 1. Account storage | One encrypted database with account-owned workspaces | Tests show that one account cannot read or change another account's data, and that deletion removes every private row |
| 2. Account API and dashboard | Login, storage notice, demo and import of old workspaces | A timeline survives a restart and opens on a second device |
| 3. Notice queue | Submissions return at once and show their state | A failing notice does not block another stream, and a restart loses none |
| 4. School subscriptions | School notices create tasks for subscribers | Two profiles receive different assessments from one extraction |
| 5. Mail agent with `.eml` folder | Pairing, preview, redaction and upload | An inspected upload contains no header identity, raw bytes or attachment |
| 6. Google connector | Mail from one label | A real Workspace account completes a login and an upload |
| 7. Microsoft connector | Mail from one folder | A school administrator approves the application and a real account completes an upload |

Merge [#36](https://github.com/NgTHung/smartnotice/pull/36) first, because step 1 builds on its accounts. Step 4 extends the source routes from [#35](https://github.com/NgTHung/smartnotice/pull/35). Steps 6 and 7 depend on the schools and must not delay the course deployment.

Model integration runs in parallel through issues [#5](https://github.com/NgTHung/smartnotice/issues/5) to [#8](https://github.com/NgTHung/smartnotice/issues/8). Without a packaged extractor for ordinary prose, real school notices and mail end as `failed`. Steps 4 to 7 can be tested with synthetic notices in the demo format, but students gain nothing from them before that model exists.

Automated tests use synthetic notices, mocked HTTP and a fake mail server. A test with a real mailbox needs its owner's consent, and its content stays out of the repository.

## Settle the team decisions

| Decision | Proposal | Blocks |
|---|---|---|
| May the service store notices, timelines and profiles after a session? The [course proposal](assignment.md#apply-the-proposal) and [issue #10](https://github.com/NgTHung/smartnotice/issues/10) exclude it. | Allow it after the user accepts the storage notice. Keep the demo temporary. Update issue #10 after the decision. | Step 1 |
| Does the public deployment need a login? | Require it for stored data and keep the demo open. | Step 2 |
| How long does an unused workspace or account stay? | Delete the workspace 180 days after the last login. Keep the account until its user or the operator deletes it. | Step 2 |
| May school notices without human review reach the extractor? | Allow it for an extractor on the service machine, and label the tasks as unreviewed. | Step 4 |
| Will each school allow app passwords or approve `Mail.Read`? | Ask the administrators early. Offer the `.eml` folder in the meantime. | Steps 6 and 7 |

The team assigns the new components. The [integration table](tracker.md#divide-integration-work) lists the owners of the existing ones.
