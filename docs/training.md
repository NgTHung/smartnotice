# Train the SmartNotice models

Use this index to find the code that trains each model in the course report and the environment it needs. Training reads the private v3.3 release, `data/annotations/split_65_15_20_v3_3_2026-11-15`, which stays outside Git. Model weights, predictions and run folders under `reports/generated/` stay outside Git too.

## Extract events from a notice

| Model | Train | Evaluate | Environment |
|---|---|---|---|
| Logistic Regression, Random Forest, LightGBM span filters | `smartnotice-candidates train` | `smartnotice-candidates evaluate` | `--extra ml` |
| ViT5 | [vit5_train.py](../tools/vit5_train.py), or its [Kaggle notebook](../tools/kaggle/vit5.ipynb) | [vit5_predict.py](../tools/vit5_predict.py), [vit5_analyze.py](../tools/vit5_analyze.py) | `--extra vit5` |
| BamiBERT by action, the model the application serves | [run_action_conditioned.py](../tools/run_action_conditioned.py), or its [Kaggle notebook](../notebook/bamibert%20pipeline%20test/08-action-conditioned-kaggle.ipynb) | [score_action_conditioned.py](../tools/score_action_conditioned.py) | `--extra ml --extra bamibert-train` |
| BamiBERT LoRA, BIO, template and rule baselines | [Notebooks 01 to 07](../notebook/bamibert%20pipeline%20test/README.md) | The same notebooks | `--extra ml --extra bamibert-train --group notebooks` |

## Decide whether an event applies to a student

Labels for this task come from the constraint rules, so scores measure agreement with those rules.

| Model | Train | Evaluate | Environment |
|---|---|---|---|
| LightGBM, the model the application serves, and Logistic Regression | `smartnotice train-applicability` | The same command writes out-of-fold scores | `--extra ml` |
| BamiBERT | [train_bamibert_ref50.py](../tools/train_bamibert_ref50.py), then [evaluate_bamibert_heldout.py](../tools/evaluate_bamibert_heldout.py) `fit` | [score_bamibert_ref50.py](../tools/score_bamibert_ref50.py), [evaluate_bamibert_heldout.py](../tools/evaluate_bamibert_heldout.py) `predict` | `--extra ml --extra bamibert-train` |
| d1-2B with LoRA | [d1_finetune.py](../tools/d1_finetune.py), then [d1_final.py](../tools/d1_final.py) | [d1_compare_folds.py](../tools/d1_compare_folds.py) | `--extra ml --extra decision-train` |
| Classifier on frozen d1-2B features | [d1_frozen_head.py](../tools/d1_frozen_head.py) | [d1_compare_folds.py](../tools/d1_compare_folds.py) | `--extra ml --extra decision-train` |

[decision_reference_pilot.py](../tools/decision_reference_pilot.py) `sample --design reference` draws the 50 profiles per event that these models share, and [heldout_sample.py](../tools/heldout_sample.py) draws the same kind of sample from the reserved splits. The pilot's `run` command sends prepared notice text to an outside provider, so use it only with notices approved for that provider.

[package_applicability_model.py](../tools/package_applicability_model.py) turns a LightGBM run made with `--fit-final` into the folder that `SMARTNOTICE_MODEL_DIR` names.

## Choose an environment

Install one row's extras at a time:

```powershell
uv sync --locked --extra ml --extra bamibert-train
```

`bamibert`, which the application uses for inference, `bamibert-train` and `decision-train` pin different `transformers` releases. uv refuses to install them together, and `vit5` combines only with `ml` and `bamibert-train`. Each needs several gigabytes of disk for PyTorch. The recorded BamiBERT runs used other PyTorch builds than `uv.lock` selects; the [data contract](interface.md#train-bamibert-on-the-lightgbm-reference-folds) and each run's record name the exact versions.

Freeze the grouped splits with [freeze_curated_split.py](../tools/freeze_curated_split.py) before training, and read the [evaluation protocol](evaluation.md) before scoring a reserved split.
