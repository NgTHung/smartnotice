"""Check that d1-2B loads, answers, and takes one LoRA training step on this GPU.

This is a software check on synthetic inputs, not research evidence. It loads
the pinned LiquidAI/d1-2B revision, answers one synthetic notice for a few
synthetic profiles in the v2 request format, then runs one LoRA forward and
backward pass over a 16-question sequence and reports time and peak memory.

    uv run --extra ml --extra decision-train python tools/d1_finetune_smoke.py

PyTorch's Windows wheels are built without flash attention, while d1's code
assumes it on any Ampere GPU. ``--no-flash`` (the default on Windows) makes
d1 use its masked SDPA path instead.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path

import torch
import torch.nn.functional as F
from smartnotice.modeling.decision_reference import CRITERIA, LABELS, TASK_V2

MODEL_ID = "LiquidAI/d1-2B"
REVISION = "a6bce774e6dde338dcc3036ceb5d91f78bf4c19e"

# Synthetic notice and profiles written for this check. They describe no real
# notice or student.
SYNTHETIC_EVENT = (
    "[SYNTHETIC] Phòng Đào tạo thông báo: sinh viên khóa 2023 ngành Công nghệ thông tin "
    "hệ chính quy đăng ký học phần học kỳ 2 trước ngày 15/12/2026."
)
SYNTHETIC_PROFILES = [
    {
        "admission_year": 2023,
        "degree_level": "undergraduate",
        "major": "Công nghệ thông tin",
        "program": "chính quy",
        "status": "enrolled",
    },
    {
        "admission_year": 2022,
        "degree_level": "undergraduate",
        "major": "Công nghệ thông tin",
        "program": "chính quy",
        "status": "enrolled",
    },
    {
        "admission_year": 2023,
        "degree_level": "undergraduate",
        "major": "Vật lý",
        "program": "chính quy",
        "status": "enrolled",
    },
    {
        "admission_year": 2023,
        "degree_level": "undergraduate",
        "major": None,
        "program": None,
        "status": "enrolled",
    },
    {
        "admission_year": 2019,
        "degree_level": "undergraduate",
        "major": "Công nghệ thông tin",
        "program": "chính quy",
        "status": "graduated",
    },
]
# Labels a reader would give the synthetic pairs; only used as training targets
# for the single gradient step, never as an accuracy measure.
SYNTHETIC_GOLD = ["APPLIES", "NOT_APPLIES", "NOT_APPLIES", "UNCLEAR", "NOT_APPLIES"]


def state() -> dict:
    return {
        "task": TASK_V2,
        "label_definitions": dict(CRITERIA),
        "event_text": SYNTHETIC_EVENT,
        "reference_date": "2026-12-01",
        "source": "web",
    }


def question(profile: dict) -> dict:
    return {
        "type": "choice",
        "instructions": {"student_profile": profile},
        "criteria": dict.fromkeys(LABELS),
    }


def remote_module(model, name: str):
    """One of the checkpoint's own modules, as transformers loaded it."""
    package = type(model).__module__.rsplit(".", 1)[0]
    return sys.modules[f"{package}.{name}"]


def gib(n: int) -> str:
    return f"{n / 2**30:.2f} GiB"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--no-flash", action=argparse.BooleanOptionalAction, default=platform.system() == "Windows"
    )
    parser.add_argument("--set-size", type=int, default=16)
    parser.add_argument("--lora-rank", type=int, default=16)
    parser.add_argument("--checkpointing", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    from peft import LoraConfig, inject_adapter_in_model
    from transformers import AutoModel

    report: dict = {
        "model": MODEL_ID,
        "revision": REVISION,
        "torch": torch.__version__,
        "gpu": torch.cuda.get_device_name(0),
        "no_flash": args.no_flash,
    }
    torch.manual_seed(42)
    t0 = time.perf_counter()
    model = AutoModel.from_pretrained(
        MODEL_ID, revision=REVISION, trust_remote_code=True, dtype=torch.bfloat16
    ).to("cuda")
    report["load_seconds"] = round(time.perf_counter() - t0, 1)
    report["memory_after_load"] = gib(torch.cuda.memory_allocated())
    report["parameters"] = sum(p.numel() for p in model.parameters())
    if args.no_flash:
        remote_module(model, "attention")._fused = lambda q: False

    # LoRA goes in before the engine exists: the engine fuses plain linears for
    # inference, and a LoRA-wrapped linear is left unfused. B starts at zero, so
    # answers before the training step are the base model's.
    names = [
        n
        for n, m in model.named_modules()
        if isinstance(m, torch.nn.Linear) and "language_model" in n and "lm_head" not in n
    ]
    leaves = sorted({n.rsplit(".", 1)[-1] for n in names})
    report["lora_targets"] = leaves
    config = LoraConfig(
        r=args.lora_rank,
        lora_alpha=args.lora_rank,
        lora_dropout=0.0,
        target_modules=rf".*language_model.*\.({'|'.join(leaves)})$",
    )
    model = inject_adapter_in_model(config, model)
    for name, p in model.named_parameters():
        p.requires_grad = "lora_" in name
    report["trainable_parameters"] = sum(p.numel() for p in model.parameters() if p.requires_grad)

    # Inference through the model's own API.
    torch.cuda.reset_peak_memory_stats()
    questions = {f"q{i}": question(p) for i, p in enumerate(SYNTHETIC_PROFILES, 1)}
    t0 = time.perf_counter()
    with torch.inference_mode():
        response = model.system_one(state(), questions)
    torch.cuda.synchronize()
    report["inference_seconds"] = round(time.perf_counter() - t0, 2)
    report["inference_peak_memory"] = gib(torch.cuda.max_memory_allocated())
    report["usage"] = response["usage"]
    report["answers"] = {
        name: {
            "choice": a["choice"],
            "probabilities": {k: round(v, 3) for k, v in a["probabilities"].items()},
        }
        for name, a in response["answers"].items()
    }

    # One training step over a full set: 16 questions after one state.
    engine = model.engine
    engine.token_budget = 1  # one sequence per forward
    prompt = remote_module(model, "prompt")
    count = args.set_size
    profiles = [SYNTHETIC_PROFILES[i % len(SYNTHETIC_PROFILES)] for i in range(count)]
    gold = [LABELS.index(SYNTHETIC_GOLD[i % len(SYNTHETIC_GOLD)]) for i in range(count)]
    asked = list(engine.named({f"q{i}": question(p) for i, p in enumerate(profiles)}).values())
    requests = [(state(), asked, [])]
    seqs = engine._sequences(requests, set_size=args.set_size)
    report["training_sequence_tokens"] = [len(s[2]) for s in seqs]

    model.train()
    if args.checkpointing:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=1e-4)
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    losses = []
    for batch in engine._batches(seqs):
        slots = []
        for row, b in enumerate(batch):
            i, first = seqs[b][:2]
            for k, ends in enumerate(seqs[b][5]):
                slots.append((row, (i, first + k), requests[i][1][first + k], ends[0]))
        logz, _ = engine._slot_logits(seqs, batch, slots, None)
        scores = torch.stack(
            [
                torch.stack(
                    [logz[j, group].max() for group in prompt.readout_ids(engine.tokenizer, q)]
                )
                for j, (_, _, q, _) in enumerate(slots)
            ]
        )
        target = torch.tensor([gold[key[1]] for _, key, _, _ in slots], device=scores.device)
        loss = F.cross_entropy(scores.float(), target)
        loss.backward()
        losses.append(loss.item())
    trainable = [p for p in model.parameters() if p.requires_grad]
    # LoRA B starts at zero, so only the B half gets a gradient on the first step.
    moved = sum(p.grad is not None and bool(p.grad.abs().sum() > 0) for p in trainable)
    report["trainable_tensors_with_gradient"] = f"{moved}/{len(trainable)}"
    optimizer.step()
    optimizer.zero_grad(set_to_none=True)
    torch.cuda.synchronize()
    report["train_step_seconds"] = round(time.perf_counter() - t0, 2)
    report["train_peak_memory"] = gib(torch.cuda.max_memory_allocated())
    report["train_loss"] = [round(x, 4) for x in losses]
    report["checkpointing"] = args.checkpointing

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    sys.stdout.buffer.write(text.encode("utf-8") + b"\n")


if __name__ == "__main__":
    main()
