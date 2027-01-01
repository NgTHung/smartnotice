# Mail Agent Upload Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a student pair a computer once, so that new school mail is redacted there and becomes tasks in their timeline.

**Architecture:** The service gets two tables for paired computers, routes to manage them, and one upload route that runs the existing BamiBERT path. The agent gets a small HTTPS client and a `run` command around the existing `deliver` loop. Error codes, not HTTP status codes, decide whether the agent finishes a message, tries it again or stops.

**Tech Stack:** Python 3.12, uv, FastAPI, SQLite, httpx, keyring, plain JavaScript. No new dependency.

**Spec:** `docs/superpowers/specs/2027-01-01-agent-upload-design.md`

## Global Constraints

- Worktree: `D:/HCMUS/ML/smartnotice-agent-upload`, branch `feat/mail-agent-upload`, based on `feat/inference-worker` (PR #52). If #52 is squash-merged first, rebase with `git rebase --onto origin/main a5d5dbc`. Do not push without the owner's consent.
- Run everything through `uv` from the repository root. Tests use invented mail and no network.
- An upload holds only `text`, `redaction_count`, `reference_date`, `stream`, `parser_warnings` and `filter_version`.
- Agent mail goes to the worker or the Space, never to the demo extractor. MIME sent to `POST /v1/notices` still reaches neither host.
- A pairing code looks like `K7QM-2XTP`, works once within 600 seconds, and replaces the previous code. An account can pair 5 computers.
- An agent token authorizes `GET /v1/agent/status` and `POST /v1/agent/notices` only. The database holds SHA-256 hashes of tokens and codes.
- The agent checks for mail every 300 seconds. Its output holds counts, dates and codes, and mail text only in the preview.
- `TERMS_VERSION` rises to 2 in the same commit as the text of the storage notice.
- Nothing that the agent sends may enter the corpus or training.
- Docs follow `docs/WRITING_GUIDE.md`. Commits use Conventional Commits without attribution trailers.

## Review Focus

- A login page or proxy error page answers an upload with status 200 and HTML: the message is not marked as finished (Task 4).
- Gmail is unreachable for a moment while the agent runs for days: the agent reports it and continues with the next pass (Task 5).
- The same mail is on two paired computers, whose stream IDs differ: one task appears, not two (Task 3).
- A computer is revoked while the model reads its mail: the timeline does not change (Task 3).
- `agent run` starts without a keyboard, for example from a task scheduler, before the student confirmed: it sends nothing and says why (Task 5).

## Decisions beyond the spec

- The upload answer holds the number of changed tasks, not the timeline, so a stolen token cannot read tasks.
- A notice that the timeline rejects with `conflict`, such as two deadlines for one task, is finished and counted. It would fail in the same way on every pass.
- The agent sends the computer name that `--name` sets, by default the host name, and the service stores it unencrypted. `pair` prints it.
- `disconnect` keeps the pairing, so choosing another folder needs no new code. A revoked token is deleted at the next contact with the service.

## Files

| File | Responsibility |
|---|---|
| `src/app/agents.py` (new) | Pairing codes, tokens and paired computers in the database |
| `src/app/agent_routes.py` (new) | Routes under `/v1/agents` and `/v1/agent` |
| `src/app/database.py`, `accounts.py`, `workspaces.py`, `spaces.py` | Schema 3, revocation, accepted storage notice, end date |
| `src/app/contracts.py`, `errors.py`, `extraction.py`, `bamibert.py`, `timeline.py`, `api.py` | Upload record, error codes and the mail path to BamiBERT |
| `src/agent/service.py` (new) | HTTPS client that turns answers into agent outcomes |
| `src/agent/cli.py`, `delivery.py`, `errors.py`, `secrets.py`, `sources.py`, `state.py` | `pair`, `run`, confirmation and saved pairing |
| `src/app/static/app.js` | `Connect mail` and the storage notice |

---

### Task 1: Store paired computers

**Files:**
- Create: `src/app/agents.py`
- Modify: `src/app/database.py`, `src/app/accounts.py` (`_change`), `src/app/workspaces.py`
- Test: `tests/test_account_storage.py`

**Interfaces:**
- Produces: `class Agents(path: Path, *, clock: Callable[[], float] = time.time)` with
  - `new_code(account: str) -> str`, which raises `AgentsFull(RuntimeError)` when 5 computers are paired
  - `pair(code: str, name: str) -> str | None`, which returns a token, or `None` for a wrong, used or expired code
  - `owner(token: str) -> Agent | None` with `Agent = NamedTuple(id: str, account: str, name: str)`
  - `list(account: str) -> list[dict]` with `id`, `name`, `paired` and `last_upload` as epoch seconds or `None`, oldest first
  - `uploaded(agent_id: str) -> None` and `revoke(account: str, agent_id: str) -> bool`
- Produces: `MAX_AGENTS = 5` and `CODE_SECONDS = 600` in `agents.py`
- Produces on `AccountWorkspaces`: `terms(account: str) -> int | None`, `accept_terms(account: str, version: int) -> None` and `ends(account: str) -> float | None`

- [ ] **Step 1: Write the failing tests** in `tests/test_account_storage.py`, with a fixture `agents` that returns `Agents(path, clock=clock)` after `owners`

```python
def test_a_code_pairs_one_computer_once(path, agents, owners):
    code = agents.new_code(owners[0])
    assert re.fullmatch("[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}", code)
    token = agents.pair(" " + code.lower().replace("-", " "), "Laptop")
    assert agents.owner(token)[1:] == (owners[0], "Laptop")
    assert agents.pair(code, "Laptop") is None
    stored = str(rows(path, "agents") + rows(path, "pairing_codes"))
    assert token not in stored and code not in stored


def test_codes_expire_and_replace_each_other(agents, owners, clock):
    first, second = agents.new_code(owners[0]), agents.new_code(owners[0])
    assert agents.pair(first, "Laptop") is None
    clock.now += 600
    assert agents.pair(second, "Laptop") is None


def test_an_account_pairs_five_computers(agents, owners):
    for number in range(5):
        agents.pair(agents.new_code(owners[0]), f"PC {number}")
    with pytest.raises(AgentsFull):
        agents.new_code(owners[0])
    assert agents.new_code(owners[1])
    assert agents.revoke(owners[0], agents.list(owners[0])[0]["id"])
    assert agents.new_code(owners[0])


def test_an_account_cannot_revoke_the_computer_of_another(agents, owners):
    token = agents.pair(agents.new_code(owners[0]), "Laptop")
    assert not agents.revoke(owners[1], agents.owner(token).id)
    assert agents.list(owners[1]) == [] and agents.owner(token)


@pytest.mark.parametrize(
    "event", ["revoke", "workspace", "password", "disable", "delete", "expiry"]
)
def test_a_token_ends_with_its_pairing(agents, accounts, workspaces, owners, clock, event):
    token, code = agents.pair(agents.new_code(owners[0]), "Laptop"), agents.new_code(owners[0])
    other = agents.pair(agents.new_code(owners[1]), "Desktop")
    if event == "expiry":
        clock.now += 180 * 24 * 3600
    else:
        {
            "revoke": lambda: agents.revoke(owners[0], agents.owner(token).id),
            "workspace": lambda: workspaces.delete(owners[0]),
            "password": lambda: accounts.set_password(ANN, PASSWORD),
            "disable": lambda: accounts.set_disabled(ANN, True),
            "delete": lambda: accounts.delete(ANN),
        }[event]()
        assert agents.owner(other)
    assert agents.owner(token) is None
    if event not in ("revoke", "expiry"):
        assert agents.pair(code, "Laptop") is None


def test_uploads_do_not_extend_the_workspace(agents, workspaces, owners, clock):
    end = workspaces.ends(owners[0])
    token = agents.pair(agents.new_code(owners[0]), "Laptop")
    clock.now += 60
    agents.uploaded(agents.owner(token).id)
    assert agents.list(owners[0])[0]["last_upload"] == clock.now
    assert workspaces.ends(owners[0]) == end


@pytest.mark.parametrize("version", [1, 2])
def test_an_older_database_gains_the_agent_tables(
    path, accounts, workspaces, owners, clock, version
):
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE agents")
        db.execute("DROP TABLE pairing_codes")
        if version == 1:
            db.execute("ALTER TABLE accounts DROP COLUMN expires")
        db.execute(f"PRAGMA user_version = {version}")
    db.close()
    agents = Agents(path, clock=clock)
    assert agents.owner(agents.pair(agents.new_code(owners[0]), "Laptop"))
    assert workspaces.load(owners[0]) == STATE
    accounts.add("student-03", PASSWORD, lifetime=60)
```

Also assert that `accept_terms` changes `terms` from 1 to 2 and keeps the stored state. In the existing version 1 test, compare with `SCHEMA_VERSION` instead of `2`.

- [ ] **Step 2: Run** `uv run pytest tests/test_account_storage.py -q`. Expected: import error for `smartnotice.app.agents`.

- [ ] **Step 3: Raise the schema to version 3.** Add both tables to `SCHEMA`, and let `_create` upgrade version 1 and 2 files in one transaction. `purge` also deletes expired codes.

```sql
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES workspaces (account_id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    paired REAL NOT NULL,
    last_upload REAL
)
CREATE TABLE IF NOT EXISTS pairing_codes (
    account_id TEXT PRIMARY KEY REFERENCES workspaces (account_id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL UNIQUE,
    expires REAL NOT NULL
)
```

- [ ] **Step 4: Implement the interfaces.** `Agents` opens the file with `connect` and calls `purge` first, as `AccountWorkspaces._db` does. Count computers and store the code in one `BEGIN IMMEDIATE` transaction. `pair` deletes the code and inserts the agent in one transaction. Ignore case, spaces and hyphens in a code. Use `random_code` from `spaces.py`, `token_urlsafe(32)` and `token_hash`. `_change` deletes the agents and the code together with the logins. `ends` uses the same later time of `accepted` and `last_login` as `purge`. `accept_terms` also sets `accepted` to the current time.

- [ ] **Step 5: Run** `uv run pytest tests/test_account_storage.py tests/test_accounts.py -q`. Expected: all pass.

- [ ] **Step 6: Commit** `feat: store paired computers and pairing codes`

### Task 2: Pair, list and revoke through the API

**Files:**
- Create: `src/app/agent_routes.py`, `tests/test_agent_api.py`
- Modify: `src/app/contracts.py`, `src/app/errors.py`, `src/app/spaces.py` (`create`), `src/app/api.py`, `docs/openapi.json`

**Interfaces:**
- Consumes: everything that Task 1 produces
- Produces: error codes `agent_revoked` (401, `AgentRevoked`), `agent_outdated` (409, `AgentOutdated`) and `terms_outdated` (409, `TermsOutdated`)
- Produces records: `PairingCode(code, expires_in)`, `PairRequest(code, name)`, `AgentToken(token)`, `PairedComputer(id, name, paired: datetime, last_upload: datetime | None)`. `name` has 1 to 40 characters without control characters. `code` has at most 20 characters and `repr=False`.
- Produces: `agent_router(agents: Agents | None, spaces: Spaces, logged_in) -> APIRouter` and `check_terms(spaces: Spaces, account: str) -> None` in `agent_routes.py`. `create_app` builds `Agents(workspaces.path, clock=workspaces.clock)` when `workspaces` is given.

- [ ] **Step 1: Write the failing tests** in `tests/test_agent_api.py`. Import the helpers `ANN`, `BINH`, `Clock`, `bearer`, `join`, `login` and `refused` from `test_account_api`. Define a local `build` fixture like the one there, and the helpers `code(client, headers)` and `pair(client, headers, name="Laptop")`, where `pair` returns the headers of the agent token.

```python
def test_a_computer_is_paired_listed_and_revoked(client):
    owner = join(client)
    answer = client.post("/v1/agents/pairing-codes", headers=owner)
    assert answer.status_code == 201 and answer.json()["expires_in"] == 600
    data = {"code": answer.json()["code"], "name": "Laptop"}
    assert set(client.post("/v1/agents", json=data).json()) == {"token"}
    refused(client.post("/v1/agents", json=data), 401, "invalid_credentials")
    (computer,) = client.get("/v1/agents", headers=owner).json()
    assert (computer["name"], computer["last_upload"]) == ("Laptop", None)
    path = "/v1/agents/" + computer["id"]
    refused(client.delete(path, headers=join(client, BINH)), 404, "not_found")
    assert client.delete(path, headers=owner).status_code == 204
    assert client.get("/v1/agents", headers=owner).json() == []


def test_pairing_attempts_are_limited_per_address(client):
    wrong = {"code": "2222-2222", "name": "Laptop"}
    answers = [client.post("/v1/agents", json=wrong) for _ in range(ADDRESS_ATTEMPTS + 1)]
    assert {a.json()["code"] for a in answers[:-1]} == {"invalid_credentials"}
    refused(answers[-1], 429, "too_many_attempts")


def test_an_older_storage_notice_blocks_pairing_only(client):
    owner = join(client)
    client.app.state.files["workspaces"].accept_terms(account_id(client, ANN), TERMS_VERSION - 1)
    refused(client.post("/v1/agents/pairing-codes", headers=owner), 409, "terms_outdated")
    assert client.get("/v1/timeline", headers=owner).status_code == 200
    accept(client, owner).raise_for_status()
    assert client.post("/v1/agents/pairing-codes", headers=owner).status_code == 201


def test_a_demo_and_a_service_without_accounts_cannot_pair(client):
    demo = bearer(client.post("/v1/demo", json={}))
    refused(client.post("/v1/agents/pairing-codes", headers=demo), 401, "login_required")
    with TestClient(create_app()) as plain:
        refused(
            plain.post("/v1/agents", json={"code": "2222-2222", "name": "PC"}),
            503,
            "storage_unavailable",
        )
```

Add `account_id(client, username)` as a helper that reads `accounts` in the test database. Also test that a sixth computer gets 409 `conflict`, that an account without a workspace gets `workspace_required`, and that names with 0 or 41 characters or a line break get `invalid_input`.

- [ ] **Step 2: Run** `uv run pytest tests/test_agent_api.py -q`. Expected: 404 or 405 answers instead of the expected ones.

- [ ] **Step 3: Implement the routes.** `POST /v1/agents` counts `address(request)` in its own `LoginThrottle(attempts=ADDRESS_ATTEMPTS)`. `check_terms` raises `TermsOutdated("Accept the current storage notice in the dashboard first")` when the stored version is below `TERMS_VERSION`. `Spaces.create` calls `accept_terms` for an existing workspace and keeps its content.

- [ ] **Step 4: Regenerate the contract** with `uv run python tools/export_openapi.py`, then run `uv run pytest tests/test_agent_api.py tests/test_account_api.py tests/test_tracker.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat: pair and revoke mail agents`

### Task 3: Accept redacted mail from an agent

**Files:**
- Modify: `src/app/contracts.py`, `src/agent/messages.py`, `src/app/extraction.py`, `src/app/bamibert.py`, `src/app/timeline.py` (`accepts`), `src/app/api.py` (`import_notice`), `src/app/agent_routes.py`, `docs/openapi.json`
- Test: `tests/test_agent_api.py`, `tests/test_worker_client.py`

**Interfaces:**
- Consumes: `Agents`, `check_terms`, the error codes of Task 2, and `import_notice`, `extract_worker` and `extract_bamibert` as they are
- Produces: `MailUpload` in `contracts.py`. Move it there unchanged, except that `parser_warnings` holds at most 20 items that match `^[a-z_]{1,64}$`. `smartnotice.agent.messages` imports it, so existing imports keep working.
- Produces: `MailReceipt(changed: int)` and `AgentStatus(name: str, deletes_on: date | None)` in `contracts.py`
- Produces: `prepare_mail(upload: MailUpload) -> Notice` in `extraction.py`
- Produces: keyword arguments `any_stream: bool = False` on `Timeline.accepts`, and `any_stream: bool = False` and `recheck: Callable[[], None] | None = None` on `import_notice`
- Produces: `MIN_FILTER_VERSION = 3` in `agent_routes.py`. `agent_router` gains a parameter `import_mail: Callable[[Workspace, Notice, str, str, Callable[[], None]], int]`, which takes the workspace, notice, stream, client address and recheck, and returns the number of changed tasks.

- [ ] **Step 1: Write the failing tests** in `tests/test_agent_api.py`. An autouse fixture replaces `api.worker_configured` with `lambda: True` and `api.extract_worker` with a recorder that appends the notice to `reads` and returns `extract_demo(notice)`. `upload(**changes)` returns a valid body with `TEXT` from `test_account_api`.

```python
def test_mail_becomes_a_task_once(client, reads):
    owner = join(client)
    agent = pair(client, owner)
    assert client.post("/v1/agent/notices", json=upload(), headers=agent).json() == {"changed": 1}
    assert client.post("/v1/agent/notices", json=upload(), headers=agent).json() == {"changed": 0}
    # Another computer has another key, so the same mail gets another stream.
    second = pair(client, owner, "Desktop")
    other = upload(stream="b" * 32)
    assert client.post("/v1/agent/notices", json=other, headers=second).json() == {"changed": 0}
    (task,) = board(client, owner)["events"]
    assert task["source"] == "email" and len(reads) == 1
    assert all(c["last_upload"] for c in client.get("/v1/agents", headers=owner).json())


def test_the_service_filters_the_text_again(client, reads):
    text = TEXT + "\nLiên hệ | an.nguyen@gmail.com"
    client.post("/v1/agent/notices", json=upload(text=text), headers=pair(client, join(client)))
    assert "an.nguyen" not in reads[0].text and "[EMAIL]" in reads[0].text


def test_mail_never_reaches_the_demo_extractor(build, monkeypatch):
    monkeypatch.setattr(api, "worker_configured", lambda: False)
    with TestClient(build(extract=lambda notice: pytest.fail("demo extractor"))) as client:
        answer = client.post("/v1/agent/notices", json=upload(), headers=pair(client, join(client)))
    refused(answer, 503, "model_unavailable")


def test_each_token_opens_its_own_routes_only(client):
    owner = join(client)
    agent = pair(client, owner)
    for path in ("/v1/timeline", "/v1/me", "/v1/agents"):
        refused(client.get(path, headers=agent), 401, "login_required")
    refused(client.post("/v1/agent/notices", json=upload(), headers=owner), 401, "agent_revoked")
    refused(client.get("/v1/agent/status"), 401, "agent_revoked")


def test_a_computer_revoked_during_extraction_adds_nothing(client, monkeypatch):
    owner = join(client)
    agent = pair(client, owner)

    def revoke_first(notice):
        (computer,) = client.get("/v1/agents", headers=owner).json()
        client.delete("/v1/agents/" + computer["id"], headers=owner)
        return extract_demo(notice)

    monkeypatch.setattr(api, "extract_worker", revoke_first)
    refused(client.post("/v1/agent/notices", json=upload(), headers=agent), 401, "agent_revoked")
    assert board(client, owner)["events"] == []


def test_the_status_warns_in_the_last_30_days(client):
    agent, clock = pair(client, join(client)), client.app.state.clock
    status = lambda: client.get("/v1/agent/status", headers=agent)
    assert status().json() == {"name": "Laptop", "deletes_on": None}
    end = datetime.fromtimestamp(clock.now + 180 * 86400, UTC).date().isoformat()
    clock.now += 151 * 86400
    assert status().json()["deletes_on"] == end
    clock.now += 30 * 86400
    refused(status(), 401, "agent_revoked")
```

Also test that `filter_version=2` gets `agent_outdated` and an older storage notice gets `terms_outdated`, both without a read, that an additional field such as `subject` gets `invalid_input`, and that text without a task gets `no_events`.

In `tests/test_worker_client.py`, use the `upstreams` fixture to check that `extract_worker` and `extract_bamibert` accept a `prepare_mail` notice and send only text and date, and that a MIME notice sent to `/v1/notices` calls neither host.

- [ ] **Step 2: Run** `uv run pytest tests/test_agent_api.py tests/test_worker_client.py -q`. Expected: the new tests fail because the routes do not exist.

- [ ] **Step 3: Implement the path.**
  - `prepare_mail` runs `prepare_text` with `PrivacyRules(personal_mail=True)`. `raw_sha256` covers the received text, because the service never has the raw bytes. `redaction_count` adds both counts. `reference_date_origin` is `email_header` or `missing`. Empty or too long text raises `InvalidInput`.
  - Both BamiBERT clients drop their `source_type` check, because the routes decide what may leave. Their length message becomes `Expected text up to N characters`.
  - `accepts(any_stream=True)` also returns `False` for a known notice with the same source type, hash and reference date in another stream.
  - `import_notice` calls `recheck` under the workspace lock, directly before `commit`.
  - The upload route checks the token, the storage notice and the filter version in this order, calls `uploaded`, and imports under `one_import` with `remote_client=address(request)`.

- [ ] **Step 4: Regenerate the contract** and run `uv run pytest tests/test_agent_api.py tests/test_worker_client.py tests/test_tracker.py tests/test_mail_agent.py tests/test_timeline_changes.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat: extract tasks from agent mail`

### Task 4: Pair the agent and call the service

**Files:**
- Create: `src/agent/service.py`, `tests/test_agent_service.py`
- Modify: `src/agent/errors.py`, `src/agent/secrets.py`, `src/agent/cli.py`

**Interfaces:**
- Consumes: the routes and error codes of Tasks 2 and 3, and `ServiceRefused` from `delivery.py`
- Produces: `class PassEnded(Exception)` in `errors.py` with `code: str` and `reference_date: date | None = None`
- Produces: `class Unpaired(AgentError)` in `errors.py`
- Produces in `service.py`: `check_address(url: str) -> str`, and `class Service(url: str, token: str = "", *, transport: httpx.BaseTransport | None = None)` with `pair(code: str, name: str) -> str`, `status() -> AgentStatus` and `send(upload: MailUpload) -> None`
- Produces on `SecretStore`: `service() -> tuple[str, str]`, which raises `AgentError` when not paired, `save_service(url: str, token: str)` and `delete_service()`
- Produces in `cli.py`: `open_service(url: str, token: str = "") -> Service`, which tests replace, and the command `agent pair <address> [--name NAME]`

- [ ] **Step 1: Write the failing tests** in `tests/test_agent_service.py` with `httpx.MockTransport`

```python
@pytest.mark.parametrize(
    "url",
    [
        "https://tracker.example.invalid/",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://[::1]:8000",
    ],
)
def test_safe_addresses_are_accepted(url):
    assert check_address(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://tracker.example.invalid",
        "http://localhost.example.invalid",
        "ftp://127.0.0.1",
        "https://user:pw@tracker.example.invalid",
        "https://tracker.example.invalid/app",
        "https://tracker.example.invalid?x=1",
        "https://tracker.example.invalid:0",
        "tracker",
    ],
)
def test_other_addresses_are_refused(url):
    with pytest.raises(AgentError):
        check_address(url)


def test_a_request_holds_only_the_upload(upload):
    requests = []
    answering(requests, 200, {"changed": 1}).send(upload)
    (request,) = requests
    assert json.loads(request.content) == upload.model_dump(mode="json")
    assert request.headers["Authorization"] == "Bearer token"


@pytest.mark.parametrize(
    "code", ["no_events", "invalid_input", "model_invalid_output", "conflict", "too_large"]
)
def test_rejected_mail_is_finished(upload, code):
    with pytest.raises(ServiceRefused) as caught:
        answering([], 422, {"code": code, "detail": "x"}).send(upload)
    assert caught.value.code == code


@pytest.mark.parametrize(
    "status,body,code",
    [
        (503, {"code": "busy"}, "busy"),
        (503, {"code": "model_unavailable"}, "model_unavailable"),
        (429, {"code": "rate_limited"}, "rate_limited"),
        (409, {"code": "session_full"}, "session_full"),
        (500, {"code": "a_later_code"}, "a_later_code"),
        (502, "<html>", "unavailable"),
        (200, "<html>Log in</html>", "unavailable"),
        (200, {"ok": True}, "unavailable"),
        (307, "", "unavailable"),
    ],
)
def test_other_failures_end_the_pass(upload, status, body, code):
    requests = []
    with pytest.raises(PassEnded) as caught:
        answering(requests, status, body).send(upload)
    assert (caught.value.code, caught.value.reference_date) == (code, upload.reference_date)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "code,text", [("agent_outdated", "Update"), ("terms_outdated", "dashboard")]
)
def test_some_answers_stop_the_agent(upload, code, text):
    with pytest.raises(AgentError, match=text):
        answering([], 409, {"code": code}).send(upload)


@pytest.mark.parametrize("code", ["agent_revoked", "workspace_required"])
def test_a_revoked_computer_must_pair_again(upload, code):
    with pytest.raises(Unpaired, match="agent pair"):
        answering([], 401, {"code": code}).send(upload)
```

Also test that a `httpx.ConnectError` and a timeout end the pass as `unavailable` without their text, and that a server `detail` or a code that does not match `^[a-z_]{1,40}$` is never shown. Test the command with the `agent` fixture pattern of `test_mail_agent.py`: `pair` prompts for the code, saves the address and token in the credential store only, and prints the computer name. A wrong code prints `The code is wrong or expired` and saves nothing.

- [ ] **Step 2: Run** `uv run pytest tests/test_agent_service.py -q`. Expected: import error for `smartnotice.agent.service`.

- [ ] **Step 3: Implement the interfaces.** Use `httpx.Client` with `trust_env=False`, `follow_redirects=False` and `Timeout(300, connect=10)`. The read timeout is longer than the worker and Space calls together. A 2xx answer counts only when it validates as the expected record. `pair` checks the address before it asks for the code. `status` prints the address, the connection result and the deletion date when the computer is paired, and makes no request otherwise. Every command that catches `Unpaired` deletes the saved pairing before it reports the error.

- [ ] **Step 4: Run** `uv run pytest tests/test_agent_service.py tests/test_mail_agent.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat: pair the mail agent with the service`

### Task 5: Run the agent

**Files:**
- Modify: `src/agent/cli.py`, `src/agent/delivery.py`, `src/agent/errors.py`, `src/agent/sources.py`, `src/agent/state.py`
- Test: `tests/test_mail_agent.py`

**Interfaces:**
- Consumes: `Service.status`, `Service.send`, `PassEnded`, `Unpaired`, `SecretStore.service` and `open_service`
- Produces: `class SourceUnavailable(AgentError)` in `errors.py`, which `GmailSource` raises for the three messages that say `Try again later`
- Produces: `AgentState.confirmed: str | None = None`
- Produces: `deliver(source, state, stream_key, send, save, outcomes: Counter[str] | None = None) -> Counter[str]`, which fills the given counter, so the caller keeps the counts when a pass ends early
- Produces: the command `agent run [--once]` and `WAIT_SECONDS = 300`

- [ ] **Step 1: Write the failing tests.** `fake` is a service whose `send` records uploads and raises the next item of a list, if any. A `run` helper answers the prompt and collects the output.

```python
def test_mail_is_sent_only_after_confirmation(agent, fake, tmp_path, answers, capsys):
    connect_and_pair(agent, tmp_path, mail(1, body="Chào Trần Thị Bích. Nộp đơn."))
    answers("no")
    with pytest.raises(SystemExit):
        agent("run", "--once")
    shown = capsys.readouterr()
    assert not fake.sent and "Nộp đơn." in shown.out and "Bích" not in shown.out
    for name in ("https://tracker.example.invalid", "SmartNotice team", "Hugging Face"):
        assert name in shown.out
    answers("yes")
    agent("run", "--once")
    agent("run", "--once")  # No prompt and no second upload.
    assert len(fake.sent) == 1


@pytest.mark.parametrize("change", ["folder", "pairing"])
def test_a_new_folder_or_pairing_asks_again(agent, fake, tmp_path, answers, change): ...


def test_without_a_keyboard_nothing_is_sent(agent, fake, tmp_path, monkeypatch, capsys):
    connect_and_pair(agent, tmp_path, mail(1))
    monkeypatch.setattr("builtins.input", raises(EOFError))
    with pytest.raises(SystemExit):
        agent("run", "--once")
    assert not fake.sent and "Nothing was sent" in capsys.readouterr().err


def test_an_outage_keeps_the_order(agent, fake, tmp_path, answers, capsys):
    connect_and_pair(agent, tmp_path, mail(1), mail(2), mail(3))
    answers("yes")
    fake.failures = [None, PassEnded("busy", date(2026, 12, 30))]
    agent("run", "--once")
    assert "busy" in (shown := capsys.readouterr().out) and "2026-12-30" in shown
    agent("run", "--once")
    first, second, again, third = [upload.stream for upload in fake.sent]
    assert second == again and len({first, second, third}) == 3


def test_a_lost_mail_server_does_not_stop_the_agent(
    agent, fake, tmp_path, answers, monkeypatch
): ...
```

Write the two tests marked `...` as follows. The first confirms, then disconnects and connects another folder, or pairs again, and asserts that the next `run` prompts again and sends nothing after `no`. The second makes the first listing raise `SourceUnavailable`, replaces `time.sleep` with a recorder that raises `KeyboardInterrupt` at its second call, and asserts one upload, `[300, 300]` and exit without a traceback.

Also test that `session_full` prints `Remove tasks`, that `Unpaired` stops the loop and deletes the pairing, that a deletion date is printed, and that output outside the preview contains no mail text. Add `confirmed` to the field set in `test_state_round_trips_without_message_content`, and check that a state file without it loads.

- [ ] **Step 2: Run** `uv run pytest tests/test_mail_agent.py -q`. Expected: failures for the unknown action `run`.

- [ ] **Step 3: Implement `run`.**
  - `confirmed` holds the SHA-256 of `address + "\0" + token` and changes only after the answer `yes`. `connect` writes a new state without it.
  - Before the prompt, print the output of `preview` with its default limit, then: `Redacted mail from <folder or label> and later messages there will go to <address>. A computer of the SmartNotice team reads the text. If it is off, Hugging Face reads it. Nothing is used for research or training.` The prompt is `Type yes to send: `.
  - Each pass loads the state file again, calls `status`, then `deliver`. Loading again keeps a date that `agent since` changed meanwhile.
  - Print one line for a pass with outcomes or a reason for its end, and skip a line that repeats the previous one. `PassEnded` and `SourceUnavailable` end the pass. Other `AgentError`s end the command. With `--once`, a pass that ended early still exits with status 0.

- [ ] **Step 4: Run** `uv run pytest tests/test_mail_agent.py tests/test_agent_service.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat: upload confirmed mail from the agent`

### Task 6: Connect mail in the dashboard and update the storage notice

**Files:**
- Modify: `src/app/static/app.js`, `src/app/workspaces.py` (`TERMS_VERSION = 2`), `tests/test_api.py` (use `TERMS_VERSION` instead of `1`)
- Test: `tests/test_agent_api.py`, and a check in the browser

PR #51 replaces this dashboard, but the project owner decided on 2027-01-02 not to wait for it. Use `app.js`, and say in the pull request that #51 must carry over the notice and `Connect mail`.

- [ ] **Step 1: Write the failing test.** `test_the_storage_notice_names_every_recipient` asserts that `TERMS_VERSION == 2` and that the served file with the notice contains `Hugging Face` and `SmartNotice team`.

- [ ] **Step 2: Extend `showStorageNotice`.** Add to the stored data: `the names of paired computers and the times of their last uploads`. Add this paragraph:

> If you connect mail, the program on your computer removes personal details and sends the remaining text and date here. A computer of the SmartNotice team reads the text to find tasks. If it is off, Hugging Face reads it. Mail is not used for research or training.

Split the text from the welcome page, so a dialog can show the same text with `Accept` for an account that accepted an older version.

- [ ] **Step 3: Add `mailSection()`** to the Account dialog of a logged-in user, before `watcherSection()`. The button `Connect mail` opens a dialog with:
  - the paired computers with name, last upload or `No upload yet`, and `Revoke`
  - `New code`, which shows the code, `Works once within ten minutes.` and the commands `smartnotice agent pair <location.origin>`, `smartnotice agent connect folder <path>` and `smartnotice agent run`
  - after `terms_outdated`, the storage notice. `Accept` sends `PUT /v1/workspace` and then requests the code again.

Build names with `el`, which creates text nodes, never with HTML strings.

- [ ] **Step 4: Check it in a browser** with an invented account on a local service: pair, upload one invented `.eml`, see the last upload time, revoke. Set `terms_version` to 1 in the local database and check that the timeline still opens and that `New code` shows the notice. Check the dialog at a width of 375 pixels.

- [ ] **Step 5: Run** `uv run pytest tests/test_agent_api.py tests/test_account_api.py tests/test_api.py tests/test_public_limits.py -q`. Expected: all pass.

- [ ] **Step 6: Commit** `feat: connect mail from the dashboard`

### Task 7: Document and verify the change

**Files:**
- Modify: `docs/tracker.md`, `docs/interface.md`, `docs/collection.md`, `README.md`, `docs/system-design-2026-12-22.md` (status note only)

- [ ] **Step 1: Update the documents.** Replace `Preview mail on your computer` in the tracker guide with the full procedure, the answer table of the spec with the printed codes, and how to revoke a computer. Add the routes, error codes and schema 3 to the API and storage sections. State in the collection protocol that agent mail is not research data. State that `TERMS_VERSION` 2 asks existing accounts only when they connect mail, and that a new service address requires pairing again.

- [ ] **Step 2: Run the complete checks**, the test files in parallel parts: `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv lock --check`, `uv run smartnotice demo` and `git diff --check`. Expected: no failure.

- [ ] **Step 3: Commit** `docs: explain how to connect mail`

### Task 8: Test the hosted instance

The coordinator runs this task, not a subagent, because it uses credentials and the live host. The project owner enabled accounts there on 2027-01-02 and closed registration, so an operator command creates the test account.

- [ ] **Step 1: Deploy the branch** with the accounts file and closed registration kept. Check `/health`, `/v1/auth`, the upgraded schema, and that the request log shows the address of the calling computer, not that of the proxy.

- [ ] **Step 2: Create an invented account** with `smartnotice account add` in the container. Log in and accept the storage notice.

- [ ] **Step 3: Send one invented `.eml`** from the Windows laptop with `--state` in a temporary folder: pair, connect, run `--once` and confirm. Expected: one task in the timeline and `bamibert: worker answered` in the log.

- [ ] **Step 4: Stop the worker** and send a second invented `.eml`. Expected: one more task and `bamibert: space answered`. Start the worker again.

- [ ] **Step 5: Revoke the computer** and run the agent again. Expected: it asks to pair again, and the credential store holds no token. Check that neither log contains mail text. Then delete the invented account.

- [ ] **Step 6: Record the result** in `reports/validation-<date>-agent-upload.md` without host names, and commit `test: record the mail agent on the hosted instance`.
