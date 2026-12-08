"""Load ViT5, batch window examples, compute token loss, and generate targets with torch.

Training orchestration lives in ``tools/vit5_train.py``; this module holds the pieces that
training and prediction share. Generation keeps ``<unk>`` tokens so that
``vit5_format.parse`` can read the output.
"""

import contextlib
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import torch
from smartnotice.modeling.vit5_examples import Example, decode_ids
from smartnotice.modeling.vit5_format import FORMAT_TOKENS
from transformers import AddedToken, AutoModelForSeq2SeqLM, AutoTokenizer

MODEL = "VietAI/vit5-base"
REVISION = "2209a38d735ede63e88f5aa52bcdc11a05a37b85"
FORMAT_FILE = "vit5_format.json"
PRECISIONS = ("fp32", "bf16", "fp16")


@dataclass(frozen=True)
class FormatConfig:
    """Settings a checkpoint needs to rebuild its inputs at prediction time."""

    model: str = MODEL
    revision: str = REVISION
    max_source: int = 1024
    max_target: int = 1024
    overlap_sentences: int = 1

    def save(self, directory: Path) -> None:
        """Write the settings next to a saved checkpoint."""
        text = json.dumps(asdict(self), ensure_ascii=False, indent=2)
        (directory / FORMAT_FILE).write_text(text + "\n", encoding="utf-8")

    @classmethod
    def load(cls, directory: Path) -> "FormatConfig":
        """Read the settings saved with a checkpoint."""
        return cls(**json.loads((directory / FORMAT_FILE).read_text(encoding="utf-8")))


def load_tokenizer(source: str | Path, revision: str | None = None):
    """Load the ViT5 tokenizer and make sure it holds the format tokens.

    The pretrained vocabulary has no ``@``, ``|`` or newline, so they are added as
    tokens matched before normalization. A saved checkpoint already holds them.
    """
    tokenizer = AutoTokenizer.from_pretrained(source, revision=revision)
    tokenizer.add_tokens([AddedToken(token, normalized=False) for token in FORMAT_TOKENS])
    return tokenizer


def load_model(source: str | Path, device: torch.device, tokenizer, revision: str | None = None):
    """Load a ViT5 encoder-decoder in float32, sized for the tokenizer, on ``device``.

    Transformers draws the new embedding rows for the format tokens from a normal
    distribution with the mean and covariance of the pretrained rows; a saved checkpoint
    keeps its trained rows.
    """
    model = AutoModelForSeq2SeqLM.from_pretrained(source, revision=revision, dtype=torch.float32)
    if model.get_input_embeddings().num_embeddings != len(tokenizer):
        model.resize_token_embeddings(len(tokenizer))
    return model.to(device)


def autocast(device: torch.device, precision: str):
    """Return the autocast context for a precision name; fp32 disables autocast.

    Raises ``ValueError`` for an unknown precision.
    """
    if precision not in PRECISIONS:
        raise ValueError(f"Unknown precision: {precision}")
    if precision == "fp32":
        return contextlib.nullcontext()
    dtype = torch.bfloat16 if precision == "bf16" else torch.float16
    return torch.autocast(device_type=device.type, dtype=dtype)


def encode_sources(tokenizer, examples: list[Example], max_source: int) -> dict:
    """Tokenize and pad window inputs, truncating to ``max_source`` tokens."""
    return tokenizer(
        [example.source for example in examples],
        max_length=max_source,
        truncation=True,
        padding=True,
        return_tensors="pt",
    )


def encode_targets(tokenizer, examples: list[Example], max_target: int) -> torch.Tensor:
    """Tokenize targets as labels padded with -100 so padding adds no loss.

    Raises ``ValueError`` when an example has no target.
    """
    if any(example.target is None for example in examples):
        raise ValueError("Training examples need targets")
    encoded = tokenizer(
        [example.target for example in examples],
        max_length=max_target,
        truncation=True,
        padding=True,
        return_tensors="pt",
    )
    labels = encoded["input_ids"]
    labels[encoded["attention_mask"] == 0] = -100
    return labels


@torch.no_grad()
def token_loss(
    model,
    tokenizer,
    examples: list[Example],
    *,
    max_source: int,
    max_target: int,
    batch_size: int,
    device: torch.device,
    precision: str = "fp32",
) -> float:
    """Return the mean cross-entropy per target token under teacher forcing.

    Every target token (end-of-sequence included) has equal weight, so the value is
    comparable with the token-weighted training loss. Returns 0.0 for no examples.
    """
    model.eval()
    total, tokens = 0.0, 0
    for begin in range(0, len(examples), batch_size):
        batch = examples[begin : begin + batch_size]
        inputs = encode_sources(tokenizer, batch, max_source).to(device)
        labels = encode_targets(tokenizer, batch, max_target).to(device)
        with autocast(device, precision):
            loss = model(**inputs, labels=labels).loss
        count = int((labels != -100).sum())
        total += loss.float().item() * count
        tokens += count
    return total / tokens if tokens else 0.0


@torch.no_grad()
def generate(
    model,
    tokenizer,
    examples: list[Example],
    *,
    max_source: int,
    max_new_tokens: int,
    batch_size: int,
    device: torch.device,
    precision: str = "fp32",
    num_beams: int = 1,
) -> tuple[list[str], dict]:
    """Generate one decoded target per example, in example order.

    Examples are batched by source length to limit padding. The returned timing reports
    seconds, windows, and how many outputs reached ``max_new_tokens`` (possibly cut).
    """
    model.eval()
    order = sorted(range(len(examples)), key=lambda i: len(examples[i].source))
    outputs: list[str] = [""] * len(examples)
    reached_limit = 0
    started = time.perf_counter()
    for begin in range(0, len(order), batch_size):
        indices = order[begin : begin + batch_size]
        batch = encode_sources(tokenizer, [examples[i] for i in indices], max_source)
        batch = {key: value.to(device) for key, value in batch.items()}
        with autocast(device, precision):
            generated = model.generate(
                **batch, max_new_tokens=max_new_tokens, num_beams=num_beams, do_sample=False
            )
        for index, ids in zip(indices, generated.tolist(), strict=True):
            # ids[0] is the decoder start token; padding follows the end-of-sequence token.
            body = ids[1:]
            if tokenizer.eos_token_id in body:
                body = body[: body.index(tokenizer.eos_token_id)]
            else:
                body = [i for i in body if i != tokenizer.pad_token_id]
                reached_limit += 1
            outputs[index] = decode_ids(tokenizer, body)
    seconds = time.perf_counter() - started
    timing = {
        "seconds": seconds,
        "windows": len(examples),
        "seconds_per_window": seconds / len(examples) if examples else 0.0,
        "outputs_at_token_limit": reached_limit,
    }
    return outputs, timing
