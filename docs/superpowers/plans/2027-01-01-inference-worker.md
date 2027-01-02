# Inference Worker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the hosted instance extract tasks from pasted web text and school pages with BamiBERT on a team GPU machine, falling back to the Hugging Face Space.

**Architecture:** A small FastAPI worker loads the trained checkpoint and answers with the payload format of the Space. The service calls the worker first and validates both answers with the same function. Only Space calls count toward the Space limits.

**Tech Stack:** Python 3.12, uv, FastAPI, httpx, PyTorch and Transformers (worker only), plain JavaScript.

**Spec:** `docs/superpowers/specs/2027-01-01-inference-worker-design.md`

## Global Constraints

- Run everything through `uv` from the repository root. Worktree: `D:/HCMUS/ML/smartnotice-inference`, branch `feat/inference-worker`. Do not push without the owner's consent.
- The service image must not contain PyTorch or Transformers, and `smartnotice.app` must never import them.
- Worker: connect timeout 3 seconds, answer timeout 30 seconds. Text limit 16,000 characters for the worker, 12,000 for the Space.
- Space limits stay 12 calls an hour, 4 per client, 8 for demos, and count Space calls only.
- `annotator_id` is `bamibert-space` for both hosts.
- Neither host logs notice text. The worker requires a bearer token and listens on `127.0.0.1` by default.
- Weights, real notices and tokens stay out of Git. Tests use invented notices and no network.
- Docs follow `docs/WRITING_GUIDE.md`. Commits use Conventional Commits without attribution trailers.

## Review Focus

- A notice with emoji or decomposed Vietnamese characters: offsets still select the exact source text (Task 1).
- The GPU machine sleeps or disconnects during an answer: the Space answers instead (Task 4).
- Something other than the worker answers on that address, such as an HTML page with status 200: the Space answers instead (Task 4).
- A notice read by the worker is revised and read by the Space: the task is revised, not duplicated, and a date the user corrected survives an unrelated change (Task 4).
- A text between 12,000 and 16,000 characters while the worker is down: a retryable error and no Space call (Task 4).

## Files

| File | Responsibility |
|---|---|
| `src/modeling/event_extractor.py` (new) | Load the checkpoint and turn prepared text into the event payload |
| `src/worker.py` (new) | HTTP routes of the worker and its startup |
| `src/app/bamibert.py` | Clients of both hosts and validation of their payload |
| `src/app/api.py` | Order of the hosts, limits and school pages |
| `tools/compare_extractors.py` (new) | Measure the worker model and compare it with the Space |

---

### Task 1: Extract events from text with the trained checkpoint

**Files:**
- Create: `src/modeling/event_extractor.py`
- Modify: `src/preprocessing/dates.py`, `pyproject.toml`, `uv.lock`
- Test: `tests/test_event_extractor.py`, `tests/test_parsers.py`

**Interfaces:**
- Produces: `normalize_time_evidence(value: str, reference_date: date | None = None) -> tuple[date | None, bool]`
- Produces: `class EventExtractor` with `load(directory: Path, device: str = "cuda") -> EventExtractor` (classmethod), `checkpoint: str` and `__call__(text: str, reference_date: date | None) -> dict`
- Produces: `build_payload(text, reference_date, spans, links) -> dict`, which needs no PyTorch
- Payload: `{"events": [{"action": SPAN, "arguments": [SPAN + {"role": str, "date": str | None, "inferred_year": bool}]}]}` with `SPAN = {"start", "end", "label", "text"}`. For a non-TIME argument, `role` equals `label`, `date` is `None` and `inferred_year` is `False`.

- [ ] **Step 1: Add the `bamibert` extra**

Add `bamibert = ["torch>=2.11,<3", "transformers>=5,<=5.5", "tokenizers>=0.22,<1"]` under `[project.optional-dependencies]`. PyPI has only CPU builds of PyTorch for Windows, so add an explicit uv index `pytorch-cu130` at `https://download.pytorch.org/whl/cu130` and use it for `torch` on Windows and Linux. The training run used 2.11.0+cu130. If the lock has no matching wheel, take the nearest CUDA index that has one and record it in the commit message.

Run: `uv lock && uv sync --locked --all-groups --extra ml --extra bamibert && uv run python -c "import torch; print(torch.__version__, torch.cuda.is_available())"`
Expected: a CUDA build and `True`

- [ ] **Step 2: Write the failing date test** in `tests/test_parsers.py`

```python
@pytest.mark.parametrize(
    "value,expected",
    [
        ("trước ngày 25/12/2026", (date(2026, 12, 25), False)),
        ("25.12.2026", (date(2026, 12, 25), False)),
        ("đến hết ngày 25/12", (date(2026, 12, 25), True)),
        ("10/12 đến 12/12", (None, False)),
        ("trong 3 ngày", (None, False)),
    ],
)
def test_a_date_with_a_cue_is_normalized(value, expected):
    assert normalize_time_evidence(value, date(2026, 12, 1)) == expected
```

- [ ] **Step 3: Copy `normalize_time_evidence` and `_DATE_WITH_CUE`** from `origin/mode/bamibert-task1:src/preprocessing/dates.py`. Run `uv run pytest tests/test_parsers.py`. Expected: PASS

- [ ] **Step 4: Write the failing payload tests** in `tests/test_event_extractor.py`

```python
TEXT = "Sinh viên nộp hồ sơ trước ngày 25/12/2026."


def key(value, label, text=TEXT):
    start = text.index(value)
    return start, start + len(value), label


def test_a_payload_passes_the_service_validation():
    action, day = key("nộp hồ sơ", "ACTION"), key("25/12/2026", "TIME")
    payload = build_payload(TEXT, None, {action, day}, {(action, day, "DEADLINE")})
    notice = prepare_input(WebInput(kind="web", stream="s", text=TEXT))
    annotation = _annotation(notice, payload)
    assert annotation.events[0].arguments[0].normalized_date == date(2026, 12, 25)


def test_an_argument_with_two_roles_is_left_out():
    action, day = key("nộp hồ sơ", "ACTION"), key("25/12/2026", "TIME")
    links = {(action, day, "DEADLINE"), (action, day, "START")}
    assert build_payload(TEXT, None, {action, day}, links)["events"][0]["arguments"] == []


def test_text_without_an_action_has_no_events():
    assert build_payload(TEXT, None, {key("25/12/2026", "TIME")}, set()) == {"events": []}
```

- [ ] **Step 5: Implement `build_payload`.** One event per ACTION span, in source order. Omit an (action, argument) pair that has more than one role, as `tools/score_action_conditioned.py` on the model branch does. Import PyTorch and Transformers inside `EventExtractor` code paths only, so this function works without them. Run the tests. Expected: PASS

- [ ] **Step 6: Write the failing model tests**, after `torch = pytest.importorskip("torch")` and `pytest.importorskip("transformers")`

Write a fixture `tiny(tmp_path)` that saves a checkpoint directory: a `RobertaConfig` with `hidden_size=32`, one layer and two heads, a character-level `tokenizers` tokenizer, random `span.pt` and `role.pt` in half precision, and a `run.json` whose `span_cuts` and `role_cuts` are all 0.0. Monkeypatch `event_extractor.CHECKPOINT` with their hashes.

```python
@pytest.mark.parametrize("text", [TEXT, "📢 Nộp đơn 🎓 25/12.", unicodedata.normalize("NFD", TEXT)])
def test_every_span_selects_its_source_text(tiny, text):
    events = EventExtractor.load(tiny, "cpu")(text, None)["events"]
    spans = [s for e in events for s in (e["action"], *e["arguments"])]
    assert spans and all(text[s["start"] : s["end"]] == s["text"] for s in spans)


def test_a_text_longer_than_one_window_is_read_to_its_end(tiny):
    events = EventExtractor.load(tiny, "cpu")(TEXT + "\n" + "a b. " * 200, None)["events"]
    assert max(e["action"]["end"] for e in events) > 400


def test_a_changed_checkpoint_is_refused(tiny):
    (tiny / "span.pt").write_bytes(b"other")
    with pytest.raises(ValueError, match="span.pt"):
        EventExtractor.load(tiny, "cpu")
```

- [ ] **Step 7: Implement `EventExtractor`**

Adapt `BoundaryModel`, `_windows`, `_actions`, `_examples`, `_batch`, `_scores` and the threshold logic of `_save_predictions` from `origin/mode/bamibert-task1:tools/run_action_conditioned.py`, without the training branches. Name that commit and its author in the module docstring. Decisions:

- `CHECKPOINT = {"span.pt": "2aeb31e69a949f93ffdccc38a7b3a2be91e0310d9ec2e243b348fb26e083fcbc", "role.pt": "b3af2989bbcaf1c33aa249fae2253012c5b219814bb3f3cfaea6d2a0981e0da9"}`. `load` raises `ValueError` naming a file whose SHA-256 differs. `checkpoint` is the first 12 characters of the `role.pt` hash.
- Build each encoder with `AutoModel.from_config`, because both files hold all encoder weights. The two stages have different weights and need two models. Use `torch.load(..., weights_only=True)`.
- Find `config.json` and `tokenizer.json` with `rglob`, because the archive nests them.
- Sentences come from `segment_sentences(text)`, as in the service.
- Use batches of 8 and `torch.inference_mode()`.

Run: `uv run pytest tests/test_event_extractor.py`
Expected: PASS

- [ ] **Step 8: Commit** with `feat: extract events with the trained BamiBERT checkpoint`

---

### Task 2: Measure the model and compare it with the Space

**Files:**
- Create: `tools/compare_extractors.py`, `reports/validation-<date>-inference-worker.md`

**Interfaces:**
- Consumes: `EventExtractor.load`, and `_request(client, notice)` from `src/app/bamibert.py`

- [ ] **Step 1: Get the weights.** Download the archive linked from `notebook/bamibert pipeline test/08-bamibert-theo-cong-viec.md` on `origin/mode/bamibert-task1`. Check that its SHA-256 is `ddc40f4b239b3289bcb434621583953c0f6c5502080d01897608b2210092c05a` and unpack it into a new folder outside the repository. If Drive asks for access, ask the owner.

- [ ] **Step 2: Write `tools/compare_extractors.py`** with `--model PATH` and `--space`. It holds five invented Vietnamese notices: one short, one with two actions that share a date, one with a table row, one without a task, and one of about 10,000 characters. For each it prints the seconds of the second run, the number of events and, with `--space`, whether both payloads are equal. At the end it prints `torch.cuda.max_memory_allocated()`. It prints no token.

- [ ] **Step 3: Run it**

Run: `uv run --extra bamibert python tools/compare_extractors.py --model <folder> --space`
Expected: every notice takes less than 30 seconds and every payload is equal. `--space` needs `SMARTNOTICE_HF_TOKEN` from the owner and uses Space quota for five calls.

- [ ] **Step 4: Stop and ask the owner** if a notice takes longer or a payload differs. A difference can mean that the Space runs another checkpoint.

- [ ] **Step 5: Record** hardware, versions, checkpoint hashes, times and differences in the report. State that the notices are synthetic and that the run does not measure model quality. Commit with `test: measure BamiBERT extraction on the team GPU`

---

### Task 3: Serve the model as a worker

**Files:**
- Create: `src/worker.py`
- Modify: `src/cli.py`
- Test: `tests/test_worker.py`

**Interfaces:**
- Consumes: `EventExtractor`
- Produces: `create_worker(extract: Callable[[str, date | None], dict], *, token: str, checkpoint: str) -> FastAPI`
- Produces: `serve(model: Path, host: str, port: int) -> None` and the command `smartnotice worker --model PATH [--host 127.0.0.1] [--port 8100]`
- Routes: `GET /health` returns `{"checkpoint": str}`. `POST /v1/extract` takes `{"text": str, "reference_date": date | null}` and returns the payload of Task 1.

- [ ] **Step 1: Write the failing tests** with a `TestClient` around `create_worker(extract, token="secret", checkpoint="abc")`

```python
def test_the_worker_returns_the_events(client):
    body = {"text": "Nộp hồ sơ.", "reference_date": "2026-12-01"}
    response = client.post("/v1/extract", json=body, headers=AUTH)
    assert response.json() == {"events": []}
    assert calls == [("Nộp hồ sơ.", date(2026, 12, 1))]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_a_caller_without_the_token_is_refused(client, headers):
    assert client.post("/v1/extract", json={"text": "a"}, headers=headers).status_code == 401
    assert calls == []


def test_a_failure_reveals_no_text(
    failing_client, caplog
):  # extract raises ValueError("private-detail")
    response = failing_client.post("/v1/extract", json={"text": "private-detail"}, headers=AUTH)
    assert response.status_code == 503
    assert "private-detail" not in response.text + caplog.text


def test_a_text_above_the_limit_is_refused(client):
    response = client.post("/v1/extract", json={"text": "a" * 16001}, headers=AUTH)
    assert response.status_code == 422 and "aaa" not in response.text


def test_the_worker_needs_a_token(monkeypatch, tmp_path):
    monkeypatch.delenv("SMARTNOTICE_WORKER_TOKEN", raising=False)
    with pytest.raises(ValueError, match="SMARTNOTICE_WORKER_TOKEN"):
        serve(tmp_path, "127.0.0.1", 8100)
```

Add a test that two concurrent requests never run `extract` at the same time.

- [ ] **Step 2: Run them.** `uv run pytest tests/test_worker.py`. Expected: FAIL, no module `smartnotice.worker`

- [ ] **Step 3: Implement the worker.** Compare tokens with `hmac.compare_digest` and hold one lock around `extract`. Replace the default validation handler, because it echoes the input. Log failures with `origin(exc)` from `src/app/errors.py`. Turn off `/docs`, `/redoc` and the access log. `serve` checks the token before it loads the model and imports `EventExtractor` inside the function, so the CLI works without PyTorch.

- [ ] **Step 4: Run the tests.** Expected: PASS

- [ ] **Step 5: Commit** with `feat: serve BamiBERT extraction to the hosted instance`

---

### Task 4: Call the worker first and fall back to the Space

**Files:**
- Modify: `src/app/bamibert.py`, `src/app/errors.py`, `src/app/api.py` (`run_limited`, `__getattr__`), `compose.yaml`, `.env.example`
- Test: `tests/test_worker_client.py`; existing tests in `tests/test_tracker.py`, `tests/test_api.py` and `tests/test_account_api.py` stay unchanged and pass

**Interfaces:**
- Produces in `errors.py`: `class WorkerUnavailable(ModelUnavailable)`, raised only when the Space should be tried
- Produces in `bamibert.py`: `extract_worker(notice: Notice) -> Annotation`, `worker_configured() -> bool`, `space_configured() -> bool`, `configured() -> bool` (either), `check_worker_settings() -> None`, `SPACE_TEXT = 12000`
- `extract_bamibert` keeps its name and calls the Space only

- [ ] **Step 1: Write the failing client tests.** Use `httpx.MockTransport` as `test_space_opt_in` does, with separate handlers for the worker and Space addresses that count calls. Set `SMARTNOTICE_WORKER_URL=http://100.64.0.1:8100`, `SMARTNOTICE_WORKER_TOKEN` and `SMARTNOTICE_HF_TOKEN`. Submit through `POST /v1/notices`.

| Test name | Worker behavior | Expected |
|---|---|---|
| `test_the_worker_answers_first` | Valid events | 200, no Space call, `extractor == "bamibert-space"` |
| `test_no_task_needs_no_second_opinion` | `{"events": []}` | 422 `no_events`, no Space call |
| `test_an_unavailable_worker_is_replaced` (parametrized) | `ConnectError`, `ConnectTimeout`, `ReadTimeout`, `RemoteProtocolError`, 401, 500, 503, 200 with HTML, 200 with `[]` | 200, one Space import |
| `test_wrong_offsets_are_not_retried` | An action whose `end` is off by one | 502 `model_invalid_output`, no Space call |
| `test_worker_calls_use_no_space_quota` | Valid events, `REMOTE_IMPORTS_PER_CLIENT` set to 1, three streams | Three times 200 |
| `test_fallbacks_use_space_quota` | `ConnectError`, the same limit, two streams | 200, then 429 |
| `test_a_worker_alone_reports_an_outage` | `ConnectError`, no Space token | 503 `model_unavailable` |
| `test_a_long_text_waits_for_the_worker` | `ConnectError`, 12,001 characters | 503 `model_unavailable`, no Space call, no quota used |
| `test_a_long_text_reaches_the_worker` | Valid events, 12,001 characters | 200 |
| `test_a_revision_from_the_other_host_keeps_the_task` | Valid events first, then `ConnectError` for a revised text in the same stream | One task with the revised channel, and the deadline the user corrected in between |

Also assert that the worker request has exactly the keys `text` and `reference_date` and the worker token, and that the Space never receives the worker token.

- [ ] **Step 2: Run them.** `uv run pytest tests/test_worker_client.py`. Expected: FAIL

- [ ] **Step 3: Implement the client.** `POST {SMARTNOTICE_WORKER_URL}/v1/extract` with `httpx.Timeout(30, connect=3)` and `trust_env=False`, so a proxy never sees the token. Every `httpx.HTTPError`, and a body that is not an object with an `events` list, raises `WorkerUnavailable`. `_annotation` validates the events, and its errors pass through. Log `bamibert: worker answered`, `bamibert: worker unavailable (<exception type or status>)` or `bamibert: space answered`.

- [ ] **Step 4: Change `run_limited`.** Hold the remote slots and the demo's hourly count around both attempts. Try the worker when `worker_configured()`. On `WorkerUnavailable`, raise it again when `space_configured()` is false or the text exceeds `SPACE_TEXT`. Otherwise check and charge the Space limits, then call `extract_bamibert`. Without a worker, the checks and their order stay as they are, which `test_remote_preflight_preserves_local_quota` pins.

- [ ] **Step 5: Check the settings at startup.** `check_worker_settings()` raises `ValueError` with the variable name when the URL is not `http` or `https`, or when only one of the two worker variables is set. Call it in `__getattr__`, and test both cases. Pass both variables through `compose.yaml` with empty defaults and describe them in `.env.example`.

- [ ] **Step 6: Run** `uv run pytest`. Expected: PASS

- [ ] **Step 7: Commit** with `feat: extract on the team worker and fall back to the Space`

---

### Task 5: Use BamiBERT for school pages

**Files:**
- Modify: `src/app/contracts.py` (`UrlInput`), `src/app/api.py` (`ingest`), `src/app/static/app.js`, `docs/openapi.json`, `docs/interface.md`, `docs/tracker.md`, `docs/system-design-2026-12-22.md`
- Test: `tests/test_page_input.py`

**Interfaces:**
- Consumes: `run_limited` of Task 4 through `import_notice(..., remote_client=...)`
- Produces: `UrlInput.use_bamibert: bool = Field(default=False, strict=True)`

- [ ] **Step 1: Write the failing tests** with the `site` and `client` fixtures and a stubbed `api.extract_worker`

```python
def test_a_school_page_can_use_bamibert(client, worker):
    response = client.post(
        "/v1/notices",
        json={"kind": "url", "url": URL, "use_bamibert": True},
        headers=bearer(client),
    )
    assert response.status_code == 200 and len(worker.notices) == 1
    assert worker.notices[0].reference_date is None


def test_a_school_page_stays_local_without_the_flag(client, worker):
    submit(client)
    assert worker.notices == []
```

Add `test_an_unchanged_page_is_extracted_once`, which submits the same page twice with the flag and expects one worker call.

- [ ] **Step 2: Run them.** Expected: FAIL, because `use_bamibert` is an unknown field

- [ ] **Step 3: Implement the field** and pass `remote_client=address(request) if data.use_bamibert else None` for pages

- [ ] **Step 4: Update the dashboard.** Add the checkbox to the school page form and use one shared label in both forms: `Use BamiBERT. The redacted text and the publication date go to a computer of the SmartNotice team. If it gives no usable answer, they also go to Hugging Face. Use this only for public or invented notices.` While it runs, show `Extracting with BamiBERT. This can take a few minutes…`. Keep the message for an unconfigured server.

- [ ] **Step 5: Update the documents.** Run `uv run python tools/export_openapi.py`. In `interface.md`, describe both hosts, the limits and the fallback. In `tracker.md`, add how to start the worker and set the two variables. In the application design, record the decisions of 2027-01-01 on the worker and on public pages added by a user.

- [ ] **Step 6: Run** `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run smartnotice demo` and `git diff --check`. Expected: all pass

- [ ] **Step 7: Check both forms in a browser** against a local service with a stub worker

- [ ] **Step 8: Commit** with `feat: read school pages with BamiBERT`

---

### Task 6: Run the live test

**Files:**
- Modify: the report of Task 2, `docs/tracker.md` if a step was missing

Ask the owner before changing anything on the hosted instance, and let the owner enter tokens.

- [ ] **Step 1: Confirm the image has no PyTorch.** `docker compose build`, then `docker compose run --rm tracker python -c "import torch"`. Expected: `ModuleNotFoundError`

- [ ] **Step 2: Start the worker** on the GPU machine with `--host` set to its Tailscale address. Allow the port in the Windows firewall for the hosted instance's Tailscale address only.

- [ ] **Step 3: Check the route from the container on the hosted instance.** Request `<worker URL>/health` with Python inside the container. Send an `Authorization: Bearer` header using the container's `SMARTNOTICE_WORKER_TOKEN`. Expect the checkpoint prefix of Task 2. An HTTP 401 confirms the route is reachable and indicates a wrong token. Check from a device outside the tailnet that the port does not answer.

- [ ] **Step 4: Submit one invented notice** with BamiBERT on the hosted instance. Expected: the task appears and the log says `worker answered`.

- [ ] **Step 5: Stop the worker, open a new demo and submit it again.** Expected: the same task, and the log says `space answered`.

- [ ] **Step 6: Record both runs** with times in the report. Commit with `test: record the worker and fallback on the hosted instance`
