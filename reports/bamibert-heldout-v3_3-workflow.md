# Run BamiBERT on the v3.3 applicability holdouts

Train a fresh BamiBERT classifier from the pinned pretrained checkpoint, then evaluate it on the frozen `test` and `domain_test` samples. All model fitting, calibration, and threshold selection use development data. The holdouts are used for inference and evaluation after the model and decision settings are frozen.

The final fit uses **all 85,450 development pairs outside the 36 calibration groups**. Leave `--pair-cap` out of the training command. Setting a cap subsamples the fitting pairs and changes the training protocol. The run record must show `model_config.pair_cap: null`.

## Set up the runtime and inputs

Run the PowerShell blocks from the repository root on `feat/bamibert-applicability`. Use a clean checkout so model provenance records `git_dirty: false`. If you keep an uncommitted copy of this guide in the repository, commit it or run the commands from a separate clean checkout. Each timestamped output path below is for a fresh run. The runtime requires CUDA with native bfloat16 support. [BamiBERT runtime and data contract](../docs/interface.md#train-bamibert-on-the-lightgbm-reference-folds)

~~~powershell
$runId = Get-Date -Format 'yyyyMMdd-HHmmss'
$release = 'data/annotations/split_65_15_20_v3_3_2026-11-15'
$heldout = 'data/annotations/heldout-ref50-2026-12-08'
$snapshot = "data/processed/applicability-v3_3-ref50-$runId"
$baseCheckpoint = "tmp/bamibert-base-$runId"
$cvRun = "reports/generated/applicability/bamibert-$runId/cv"
$finalRun = "reports/generated/applicability/bamibert-$runId/final"
$freezeFile = "reports/validation-bamibert-$runId/final_record.json"

$env:UV_PROJECT_ENVIRONMENT = Join-Path (Get-Location).Path "tmp/bamibert-venv-$runId"
uv sync --locked --extra ml --cache-dir .uv-cache
if ($LASTEXITCODE -ne 0) { throw 'Dependency setup failed.' }
$bamiPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts/python.exe'
uv pip install --python $bamiPython --cache-dir .uv-cache --index https://download.pytorch.org/whl/cu126 'torch==2.8.0+cu126'
if ($LASTEXITCODE -ne 0) { throw 'CUDA PyTorch installation failed.' }
uv pip install --python $bamiPython --cache-dir .uv-cache 'transformers==4.57.3'
if ($LASTEXITCODE -ne 0) { throw 'Transformers installation failed.' }
uv run --no-sync --offline --cache-dir .uv-cache python -c "import torch; assert torch.cuda.is_available() and torch.cuda.is_bf16_supported(including_emulation=False)"
if ($LASTEXITCODE -ne 0) { throw 'CUDA with native bfloat16 support is required.' }
~~~

Download the public pretrained checkpoint at revision `57bc1340debbe4e348ec549047a763caebe4a977`. Every fold and the final fit initialize from this checkpoint. [Pinned BamiBERT model card](https://huggingface.co/Qualcomm-AI-Research/BamiBERT/tree/57bc1340debbe4e348ec549047a763caebe4a977)

~~~powershell
$checkpointUrl = 'https://huggingface.co/Qualcomm-AI-Research/BamiBERT/resolve/57bc1340debbe4e348ec549047a763caebe4a977'
New-Item -ItemType Directory -Path $baseCheckpoint -ErrorAction Stop | Out-Null
foreach ($modelFile in @('config.json', 'model.safetensors', 'tokenizer.json', 'tokenizer_config.json', 'special_tokens_map.json')) {
    curl.exe --fail --location --retry 2 "$checkpointUrl/$modelFile" --output (Join-Path $baseCheckpoint $modelFile)
    if ($LASTEXITCODE -ne 0) { throw "Checkpoint download failed for $modelFile." }
}
~~~

Keep the v3.3 release and held-out package byte-for-byte intact. The release provides the grouped assignments, prepared notices, and annotations. The held-out package provides `sample.jsonl`, `sample.record.json`, `profiles.jsonl`, and `calibration_groups.json`. For held-out inference, event evidence comes from the `test` and `domain_test` notices and the corresponding rows of `reference_only_do_not_train_on_test/annotations.jsonl`. The frozen sample supplies the silver labels derived from machine-assisted annotations and the applicability rule. Keep the corpus, predictions, checkpoints, and generated run outputs in private storage outside Git. Held-out data manifest (`data/annotations/heldout-ref50-2026-12-08/sample.record.json`, private) · [Evaluation protocol](../docs/evaluation.md)

| Dataset portion | Document groups | Event–profile pairs |
|---|---:|---:|
| Development reference sample from `train` and `validation` | 357 | 93,650 |
| Calibration groups reserved within that sample | 36 | 8,200 |
| Final training pool after reserving calibration groups | 321 | 85,450 |
| `test` | 118 | 23,400 |
| `domain_test` | 29 | 14,450 |

## Build a new development snapshot and run cross-validation

Rebuild the reference sample from the v3.3 release. The recovery script verifies the sample and fold hashes. It uses 50 profiles for each event from the same bank of 397 synthetic profiles. Keep each document group intact. The cross-validation command trains on all fitting pairs within each of five folds for seeds 42, 43, and 44. It writes fresh out-of-fold probabilities and a run record. [Snapshot recovery](../tools/recover_bamibert_ref50.py) · [Cross-validation trainer](../tools/train_bamibert_ref50.py)

~~~powershell
uv run --no-sync --offline --cache-dir .uv-cache python tools/recover_bamibert_ref50.py `
  --split-dir $release --output $snapshot
if ($LASTEXITCODE -ne 0) { throw 'Snapshot recovery failed.' }

uv run --no-sync --offline --cache-dir .uv-cache python tools/train_bamibert_ref50.py `
  --split-dir $release --snapshot $snapshot --checkpoint $baseCheckpoint --output $cvRun
if ($LASTEXITCODE -ne 0) { throw 'Cross-validation failed.' }

uv run --no-sync --offline --cache-dir .uv-cache python tools/score_bamibert_ref50.py `
  --snapshot $snapshot --run $cvRun
if ($LASTEXITCODE -ne 0) { throw 'Cross-validation scoring failed.' }
~~~

## Fit the final model on every eligible pair

The input joins the action, linked `AUDIENCE` and `CONDITION` spans, and evidence sentences with the five synthetic profile fields. The tokenizer caps the combined input at 128 tokens, truncating the event part first. The model reads event text and profile fields. Structured constraints, rule reasons, and audience-policy flags stay in label provenance. [Input and final-fit script](../tools/evaluate_bamibert_heldout.py)

Fit seed 42 for two epochs. Update the last encoder block and the classification head, for 7,680,771 trainable parameters. Use the fixed cross-validation settings of 128 pairs per batch, AdamW at `1e-4`, weight decay `0.01`, gradient clipping at `1.0`, and bfloat16. The `--heldout` directory supplies only `calibration_groups.json` during this phase. The script records training loss, training-monitor Macro-F1, and calibration loss and Macro-F1 after each epoch.

~~~powershell
$changes = @(git status --porcelain)
if ($LASTEXITCODE -ne 0 -or $changes.Count -gt 0) { throw 'Start the final fit from a clean checkout.' }

uv run --no-sync --offline --cache-dir .uv-cache python tools/evaluate_bamibert_heldout.py fit `
  --split-dir $release --heldout $heldout --snapshot $snapshot --cv $cvRun `
  --checkpoint $baseCheckpoint --run $finalRun
if ($LASTEXITCODE -ne 0) { throw 'Final fit failed.' }
~~~

## Review calibration and freeze the run

The fit script selects temperature T by minimizing negative log likelihood on the 8,200 calibration pairs. It searches 1,001 log-spaced values from 0.05 to 20. It selects threshold τ from the fresh seed-42 out-of-fold **raw** probabilities. The rule chooses the lowest threshold with positive coverage and error among answered pairs at most 5%. At inference time, an `APPLIES` or `NOT_APPLIES` argmax must meet τ to count as an answer. The decision is `UNCLEAR` otherwise. T is for calibrated probabilities and τ applies to raw probabilities. [Temperature and decision rule](../src/modeling/bamibert_decision.py)

Before freezing, verify the log says `Final fit: 85450 of 85450 eligible pairs`. In `fit.json`, check the trainable parameter count and both epochs' calibration Macro-F1. In `final_record.json`, check `training.pairs = 85450`, `model_config.pair_cap = null`, and `git_dirty = false`. Review calibration coverage and risk at the development threshold. If the final calibration Macro-F1 is materially below the fresh out-of-fold estimate, pause before freezing and share `fit.json` for review.

When the checks pass, copy `final_record.json` byte for byte and commit only that copy. The prediction command compares the run record with the Git blob at `HEAD` and verifies the fitted checkpoint hashes. [Freeze contract](../docs/interface.md#freeze-the-final-bamibert-fit-before-scoring)

~~~powershell
$sourceRecord = Join-Path $finalRun 'final_record.json'
if (Test-Path -LiteralPath $freezeFile) { throw 'Choose a new freeze path.' }
New-Item -ItemType Directory -Path (Split-Path -Parent $freezeFile) -Force | Out-Null
Copy-Item -LiteralPath $sourceRecord -Destination $freezeFile -ErrorAction Stop
git add -- $freezeFile
if ($LASTEXITCODE -ne 0) { throw 'Staging the freeze record failed.' }
$stagedPaths = @(git diff --cached --name-only)
if ($LASTEXITCODE -ne 0 -or $stagedPaths.Count -ne 1 -or $stagedPaths[0] -ne $freezeFile) {
    throw 'Stage only the freeze record.'
}
git commit -m 'docs: freeze full-data BamiBERT fit before held-out scoring'
if ($LASTEXITCODE -ne 0) { throw 'Freeze commit failed.' }
$sourceBlob = git hash-object --no-filters -- $sourceRecord
if ($LASTEXITCODE -ne 0) { throw 'Could not hash the run record.' }
$committedBlob = git rev-parse "HEAD:$freezeFile"
if ($LASTEXITCODE -ne 0 -or $sourceBlob -ne $committedBlob) {
    throw 'The committed record must match the source byte for byte.'
}
~~~

## Predict once and score each holdout separately

Run prediction with the final checkpoint and committed freeze record. The script writes one row per pair to `heldout/heldout_predictions.jsonl`, with IDs, split, seed, silver label, and raw class probabilities. It also writes `heldout/scoring_record.json` with the input and output hashes. Preserve both files and keep later metric calculations separate from model tuning. [Held-out input validation](../src/modeling/bamibert_heldout_data.py)

~~~powershell
uv run --no-sync --offline --cache-dir .uv-cache python tools/evaluate_bamibert_heldout.py predict `
  --split-dir $release --heldout $heldout --run $finalRun --freeze-file $freezeFile
if ($LASTEXITCODE -ne 0) { throw 'Held-out prediction failed.' }
~~~

To report Macro-F1 for the reference-span input condition, read the saved probabilities. Use the class with the highest raw probability, compute each class's F1, and average the three classes within each split. Give each event the same total weight. The code below verifies both files against the prediction record and writes split metrics to a new `heldout_metrics.json`. It runs no model inference. [Metric definition](../src/modeling/applicability_metrics.py)

~~~powershell
@'
import json
import sys
from collections import defaultdict
from pathlib import Path

from smartnotice.io import file_sha256
from smartnotice.modeling.applicability_metrics import LABELS, compute_metrics, event_weights

heldout, run = map(Path, sys.argv[1:])
sample = heldout / "sample.jsonl"
predictions = run / "heldout" / "heldout_predictions.jsonl"
record = json.loads((predictions.parent / "scoring_record.json").read_bytes())
sample_hash = file_sha256(sample)
prediction_hash = file_sha256(predictions)
if sample_hash != record["inputs_sha256"]["sample.jsonl"]:
    raise ValueError("Held-out sample differs from the prediction record")
if prediction_hash != record["heldout_predictions_sha256"]:
    raise ValueError("Saved predictions differ from the prediction record")

fields = ("doc_id", "event_id", "profile_id", "split", "label")
by_split = defaultdict(list)
with sample.open(encoding="utf-8") as reference, predictions.open(encoding="utf-8") as output:
    for reference_row, prediction_row in zip(map(json.loads, reference), map(json.loads, output), strict=True):
        if any(reference_row[field] != prediction_row[field] for field in fields):
            raise ValueError("A prediction does not match its frozen reference pair")
        if prediction_row["seed"] != record["seed"]:
            raise ValueError("Prediction seed differs from the scoring record")
        probabilities = prediction_row["probabilities"]
        by_split[reference_row["split"]].append((
            (reference_row["doc_id"], reference_row["event_id"]),
            reference_row["label"],
            max(LABELS, key=probabilities.__getitem__),
        ))

if {split: len(rows) for split, rows in by_split.items()} != {"test": 23400, "domain_test": 14450}:
    raise ValueError("Held-out split counts do not match the frozen sample")
scores = {}
for split, rows in by_split.items():
    events, reference, predicted = zip(*rows, strict=True)
    scores[split] = compute_metrics(reference, predicted, event_weights(events))

metrics = {
    "sample_sha256": sample_hash,
    "heldout_predictions_sha256": prediction_hash,
    "final_record_sha256": record["final_record_sha256"],
    "seed": record["seed"],
    "label_origin": record["label_origin"],
    "decision": "raw argmax",
    "weighting": "event",
    "splits": scores,
}
with (run / "heldout_metrics.json").open("x", encoding="utf-8") as stream:
    json.dump(metrics, stream, indent=2, allow_nan=False)
for split, score in scores.items():
    print(f"{split}: Macro-F1 {score['macro_f1']:.6f}, {score['n_pairs']} pairs")
'@ | uv run --no-sync --offline --cache-dir .uv-cache python - $heldout $finalRun
if ($LASTEXITCODE -ne 0) { throw 'Held-out metrics failed.' }
~~~

For handoff, keep the new checkpoint, `final_record.json`, `fit.json`, `fit_rows.jsonl`, `risk_coverage.jsonl`, `heldout/`, and `heldout_metrics.json` with the run. The report's reference-input columns should use the two split-specific Macro-F1 scores from this run and identify the silver-label reference.
