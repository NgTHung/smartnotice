# Inference worker design, 2027-01-01

School pages reach an extractor that reads only the demo format, so real notices create no tasks. Mail has the same problem, and the [mail agent upload](2027-01-01-agent-upload-design.md) builds on this design to solve it. The hosted instance has 4 GB of free memory and no GPU, and the private Hugging Face Space has a small GPU quota. This design runs BamiBERT on a team machine with a GPU, which the hosted instance calls over a private network. The Space remains the fallback. It is for the contributor who builds the change.

This is a dated plan. It extends the [application design](../../system-design-2026-12-22.md). The [tracker guide](../../tracker.md) describes what the code does.

## Set the goals

- A school page or pasted web text can create tasks through BamiBERT on the hosted instance.
- The demo works when the GPU machine is off, as long as the Space answers.
- The hosted instance loads no extraction model and needs no PyTorch.
- Redacted text goes to Hugging Face only after the user was told so.

The following are outside this change:

- tasks created from school notices without a user action, which need the queue and subscriptions of steps 3 and 4 in the application design
- mail, which the [agent upload](2027-01-01-agent-upload-design.md) connects. `tools/watch.py` keeps the demo extractor.
- training, or any change to the model

The change fails, even if it runs, when mail reaches an extractor through this change, when the worker can be reached from the public internet, or when output with wrong offsets becomes a task.

## Record the evidence

| Observation on 2027-01-01 | Source |
|---|---|
| `use_bamibert` exists for pasted web text only. `extract_bamibert` refuses mail. | [`contracts.py`](../../../src/app/contracts.py), [`bamibert.py`](../../../src/app/bamibert.py) |
| School page imports use `extract_demo` in the default service. | [`api.py`](../../../src/app/api.py) |
| `WebFeed` polls and prepares pages without a model. | [`web_feed.py`](../../../src/app/web_feed.py) |
| The trained two-stage checkpoint and its inference code are on the branch `mode/bamibert-task1`, which links the weights. | Commit `30c7362` |
| A free account has 5 minutes of ZeroGPU time a day and a PRO account has 40. | [Hugging Face documentation](https://huggingface.co/docs/hub/spaces-zerogpu) |

On the ordinary test set of 126 notices, the checkpoint reached an F1 of 46.11% for typed spans, 21.85% for links and 3.51% for complete events. The reference labels are machine-assisted. Users must therefore check every extracted task. At Space revision `46c7cfa98df70a064b3fe228d67eb5cdd07dcb07`, the weights and thresholds match the release. The Space answered three calls, then refused requests. A repeat of the no-task notice returned a ZeroGPU run limit. The ZeroGPU documentation gives daily GPU time quotas and leaves the number of runs unspecified. [Validation record](../../../reports/validation-2027-01-01-inference-worker.md)

## Compare the approaches

| Approach | Advantage | Cost |
|---|---|---|
| The hosted instance calls a worker on the GPU machine and falls back to the Space | One path for pages, text and later mail. New pages work without an export. | Needs a private network between the machines |
| The GPU machine extracts school notices and pushes a feed file | School notices work while it is off | A second data path that does not help mail. The file ages. |
| The model runs on the hosted instance | No second machine | Needs PyTorch and two encoders in limited memory, without a GPU |

The project owner chose the first approach on 2027-01-01. It makes the feed file unnecessary: polling needs no model, so the hosted instance keeps doing it and calls the worker only for a notice that a user adds.

## Run the worker

`smartnotice worker --model <directory> --host <address>` loads the checkpoint once and serves two routes:

| Route | Behavior |
|---|---|
| `GET /health` | Returns the checkpoint hash |
| `POST /v1/extract` | Accepts `text` and `reference_date`, and returns the event payload that the Space returns |

The same payload lets one function validate both answers. The worker runs one extraction at a time and stores and logs no text. It requires a shared bearer token from `SMARTNOTICE_WORKER_TOKEN` and listens on `127.0.0.1` unless `--host` names another address. Use the Tailscale address of the machine, which also encrypts the connection. Do not open a router port.

Move the inference code from `mode/bamibert-task1` into `src/modeling/` and credit its author in the pull request. PyTorch and Transformers go into a new optional dependency group that the service image does not install. Weights stay out of Git. The worker compares their SHA-256 with the recorded values at startup.

## Choose the extractor

With `use_bamibert`, the service calls the worker first. `SMARTNOTICE_WORKER_URL` and `SMARTNOTICE_WORKER_TOKEN` configure it, and `SMARTNOTICE_HF_TOKEN` configures the Space. Either can be absent.

| Worker result | Action |
|---|---|
| Valid events | Use them |
| No events | Return `no_events` without calling the Space |
| No connection within 3 seconds, or no answer within 30 seconds | Call the Space |
| HTTP 401 or 5xx | Log the code and call the Space |
| Wrong offsets or labels | Return `model_invalid_output` without calling the Space |

The 30 seconds are a starting value. Set it from the measurement in the first build step.

The hourly limits of 12 calls, 4 per client and 8 for demos protect the Space quota, so only Space calls count toward them. The limits on concurrent imports cover both extractors.

Results of both hosts keep `annotator_id="bamibert-space"`. The timeline treats another identifier as another extractor and then asks the user to review its tasks again, although both hosts should run the same checkpoint. The service log names the host that answered.

The Space accepts up to 12,000 characters and the worker up to 16,000. The Space also refuses a notice when the number of predicted actions multiplied by the number of token windows exceeds 256. A long notice with many tasks can exceed this limit even within 12,000 characters. The service must report a retryable `model_unavailable` error on this refusal and reserve empty results for successful extractions. When the worker is down, a text above the Space character limit also returns `model_unavailable`, so the user can retry. Without a configured worker it stays `invalid_input`.

## Connect the inputs

`use_bamibert` is accepted for `kind: "url"` as well as for pasted web text, and the school page form gets the same checkbox. The flag stays off by default. Only the redacted text and the reference date leave the hosted instance, for either host.

The checkbox reads “Use BamiBERT. The redacted text and the publication date go to a computer of the SmartNotice team. If it gives no usable answer, they also go to Hugging Face. Use this only for public or invented notices.”

The application design allows unreviewed school notices only for an extractor on the service machine. A page that a user adds with the checkbox becomes an exception, because its text is public. The project owner approved it on 2027-01-01. Update the application design in the same change.

## Test the change

1. The normal test suite uses a fake worker, a fake Space and synthetic notices. It covers each row of the fallback table, the limits and the offsets.
2. A separate tool loads the real weights on the GPU machine, extracts synthetic notices and compares the result with the Space.
3. The last step is a live test that sends one synthetic notice to the hosted instance twice: once with the worker running and once with it stopped. Both runs must show the task in the timeline. Clear the timeline between them.

These tests check the integration and do not measure model quality.

## Build in steps

1. Measure extraction time and GPU memory per synthetic notice with the trained checkpoint. Compare the output with the Space. Stop and discuss if a notice takes longer than 30 seconds or the outputs differ.
2. Add the worker.
3. Add the client with the fallback.
4. Connect school pages and update the text of the checkbox.
5. Run the live test and record it under `reports/`.

Before the demo, call the Space once so that it is awake, and confirm that quota remains.

## Leave to the builder

Module names, the dashboard layout and the wording of messages are open. The timeouts are proposals of this design.
