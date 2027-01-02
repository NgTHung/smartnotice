# Mail agent upload design, 2027-01-01

The mail agent can connect a mail folder and preview the redacted text, but it cannot send anything. Students therefore have no automatic way to get tasks from school mail. This design adds pairing and upload, so raw mail never leaves the student's computer. It is for the contributor who builds the change.

This is a dated plan. It implements step 5 of the [application design](../../system-design-2026-12-22.md#read-mail-on-the-students-computer) without the queue of step 3. It depends on the [inference worker](2027-01-01-inference-worker-design.md), which extracts the tasks. The [tracker guide](../../tracker.md) describes what the code does.

## Set the goals

- A student pairs a computer once. New mail in the chosen folder or label then becomes tasks.
- The service receives only the fields of `MailUpload` in [`messages.py`](../../../src/agent/messages.py).
- The student sees the redacted text and the places it goes to before the first upload.
- An outage never loses mail or changes its order.

The following are outside this change:

- the notice queue. An upload waits for its extraction.
- deleting the tasks of one agent when it is disconnected. The tasks stay, and users can remove them one by one.
- the Microsoft connector, and starting the agent with the computer
- an `.eml` upload in the dashboard

The change fails, even if it runs, when raw MIME, an address or an attachment reaches the service, when mail is sent before the student confirms, or when a revoked agent can upload.

## Compare the approaches

| Approach | Advantage | Cost |
|---|---|---|
| Pair the agent and wait for each extraction | Little new server code. The agent already holds the order and the finished messages. | One message at a time, and a slow extraction holds a request |
| Pair the agent and build the queue first | Uploads return at once | Adds stored text, retries and new states before the first mail arrives |
| Send raw mail with `tools/watch.py` through an SSH tunnel | Almost no new code | The service reads raw mail, and students have no SSH access |

The project owner chose the mail agent over `tools/watch.py` on 2027-01-01. Waiting for the extraction is a proposal of this design.

## Pair a computer

1. In the Account menu, the student opens `Connect mail` and gets a pairing code such as `K7QM-2XTP`. It works once within ten minutes. A new code replaces the previous one.
2. The student runs `smartnotice agent pair https://tracker.example.invalid` and enters the code.
3. The agent receives a token and saves it in the credential store of the operating system.

The agent refuses an address without HTTPS, except on the same computer. It does not follow redirects.

An account can pair five computers. `Connect mail` lists their names and last uploads and can revoke each one. Refresh the list to see a new pairing and clear the used code. A token has no end date. It stops working when the student revokes it or deletes the workspace, when the operator resets the password or disables the account, or when the workspace expires. It authorizes the status and upload routes only.

Two tables, `agents` and `pairing_codes`, hold hashes of the tokens and codes. Both refer to the workspace, so they are deleted with it. The database schema rises to version 3, and existing files are upgraded.

| Route | Behavior |
|---|---|
| `POST /v1/agents/pairing-codes` | Return a code if the issuing login still exists in the creation transaction |
| `POST /v1/agents` | Exchange a code and a computer name for a token. Limit attempts for each address. |
| `GET /v1/agents`, `DELETE /v1/agents/{id}` | List or revoke the computers of the account |
| `GET /v1/agent/status` | Check the token and return the deletion date of the workspace when it is at most 30 days away |
| `POST /v1/agent/notices` | Accept one `MailUpload` |

## Send the mail

`smartnotice agent run` checks the folder every five minutes, and `--once` stops after one pass. The first upload requires a terminal for both input and output. The agent prints redacted text, names the recipients and asks for confirmation. The confirmation belongs to one connection and service pairing. Later runs can be unattended. A new connection or pairing requires confirmation again. Explicit `preview` supports redirected output.

Every connection has a random ID. A Gmail state must match the ID in the credential store for preview or delivery. Disconnect clears the state and only its matching Gmail credential, including a legacy credential paired with a legacy Gmail state. An operating system lock serializes state changes across processes. Network calls run outside the lock, and a finished-message save for a removed or replaced connection fails.

The agent refuses mail without a `From` header, with headers that were cut off or with undecoded base64 text, because its text could contain headers, attachments or names that the filter cannot read. It discards attachments of complete mail. Both the agent and service use personal mail filter version 4, including extended address matching and a final address-like check. The service extracts tasks with a configured BamiBERT provider. It checks authorization before each provider request and in the same transaction as a snapshot update. A deleted or expired workspace starts empty when the student accepts the notice again. Work from the old workspace cannot update the replacement.

| Answer | Agent |
|---|---|
| Tasks added, no task found, or notice already known | Marks the message as finished |
| Text rejected, invalid model output, or too many tasks | Marks it as finished and counts the reason |
| Service or model unavailable, busy, or limit reached | Ends the pass and starts with the same message next time |
| Timeline full | Ends the pass and asks the student to remove tasks |
| Token revoked | Stops and asks the student to pair again |
| Filter version too old | Stops and asks the student to update |
| Storage notice outdated | Stops and asks the student to open the dashboard |

A temporary local read failure also ends the pass and holds later mail in order. The agent names the code and local filename when known. The student can move a file out of the folder or remove the Gmail label. Permanent local rejections count as finished, including those found before confirmation.

Each account has a rolling limit of 120 uploads per hour before service preparation. When the worker cannot answer or is unconfigured, the Space limit of four notices an hour per client applies. A first run with 30 days of mail can take hours. The agent continues by itself after confirmation.

Output and logs contain counts, dates and codes. They contain no mail text or addresses, except in the preview.

## Ask for consent

The storage notice must name the team computer and Hugging Face, so `TERMS_VERSION` rises to 2. An account that accepted version 1 keeps working. `Connect mail` shows it the new notice, and pairing and upload are refused until it accepts.

The dashboard displays these paragraphs in the storage notice.

> This data is encrypted on disk, except the names of paired computers and the times of their uploads. The operator of the server can read all of it. Automatic removal can miss personal details, so check a notice before you add it.
>
> If you connect mail, the program on your computer removes personal details and sends the remaining text and date here. A computer of the SmartNotice team reads the text to find tasks. If it cannot answer, Hugging Face reads it. Mail is not used for research or training.
>
> A task and its history are deleted 90 days after its last date or change. All data is deleted 180 days after your last login or after you accepted this notice, whichever is later, or at once when you delete it under Account. Backups of the server can keep it longer. Your username and login times stay until you delete the account.

The command-line confirmation uses the same fallback sentence. The storage notice covers what the service keeps and where it sends text, the preview confirmation covers one connection and pairing, and the [collection protocol](../../collection.md) covers research. Keep agent uploads out of the corpus and training.

Redaction can miss a name, and mail can describe other people. Use invented mail for the demo.

## Test the change

1. Service tests cover each route, one-time and expired codes, revocation by every listed event, separation of accounts, the schema upgrade and the outdated notice.
2. Agent tests use a fake service and check every row of the answer table, the order after an outage, the confirmation, and that a request holds only the fields of `MailUpload`.
3. The last step is a live test: one invented `.eml` in a folder on a student computer becomes a task on the hosted instance, once through the worker and once through the Space.

## Settle before building

The project owner plans to publish the hosted instance through Tailscale Funnel, which provides HTTPS with a valid certificate, and to move to a custom domain later. The agent stores the address at pairing, so a move requires pairing again. Record the address in [#11](https://github.com/NgTHung/smartnotice/issues/11).

Funnel forwards every visitor through one local proxy. Check that the service sees the real client addresses through `FORWARDED_ALLOW_IPS`. Otherwise all students share the limits of one client.

Names of modules, messages and the dashboard layout are left to the builder. The limits, the number of computers and the scope cuts are proposals of this design.
