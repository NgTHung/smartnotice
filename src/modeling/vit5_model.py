"""Load ViT5, batch window examples, and generate targets with torch.

Training orchestration lives in ``tools/vit5_train.py``; this module holds the pieces that
training and prediction share. Generation keeps sentinel and ``<unk>`` tokens so that
``vit5_format.parse`` can read the output.
"""

import contextlib
import json
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

import torch
from smartnotice.modeling.vit5_constraint import from_tokenizer, repeats_segment
from smartnotice.modeling.vit5_examples import PREFIX, Example, decode_ids, field_confidences
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer, LogitsProcessor, LogitsProcessorList

MODEL = "VietAI/vit5-base"
REVISION = "2209a38d735ede63e88f5aa52bcdc11a05a37b85"
FORMAT_FILE = "vit5_format.json"
_SEGMENTS = re.compile(r"<extra_id_[02]>")
PRECISIONS = ("fp32", "bf16", "fp16")
REPEAT_MODES = ("off", "stop", "ban")


@dataclass(frozen=True)
class FormatConfig:
    """Settings a checkpoint needs to rebuild its inputs at prediction time."""

    model: str = MODEL
    revision: str = REVISION
    prefix: str = PREFIX
    max_source: int = 1024
    max_target: int = 1024
    overlap_sentences: int = 1
    header_tokens: int = 0

    def save(self, directory: Path) -> None:
        """Write the settings next to a saved checkpoint."""
        text = json.dumps(asdict(self), ensure_ascii=False, indent=2)
        (directory / FORMAT_FILE).write_text(text + "\n", encoding="utf-8")

    @classmethod
    def load(cls, directory: Path) -> "FormatConfig":
        """Read the settings saved with a checkpoint."""
        return cls(**json.loads((directory / FORMAT_FILE).read_text(encoding="utf-8")))


def load_tokenizer(source: str | Path, revision: str | None = None):
    """Load the ViT5 tokenizer from the hub (pinned revision) or a checkpoint directory."""
    return AutoTokenizer.from_pretrained(source, revision=revision)


def load_model(source: str | Path, device: torch.device, revision: str | None = None):
    """Load a ViT5 encoder-decoder in float32 on ``device``."""
    model = AutoModelForSeq2SeqLM.from_pretrained(source, revision=revision, dtype=torch.float32)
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


def is_repetitive(output: str, times: int = 2) -> bool:
    """Return whether one whole event or span segment occurs at least ``times`` times.

    Reference targets repeat single fields (a shared argument under several events) but
    almost never a whole segment (1 of 104 validation windows), so an identical repeated
    segment marks a decoding loop.
    """
    counts = Counter(part.strip() for part in _SEGMENTS.split(output) if part.strip())
    return bool(counts) and max(counts.values()) >= times


class SegmentRepeatGuard(LogitsProcessor):
    """Handle a decoding loop when the open segment repeats an earlier one.

    ``stop`` ends generation when the model would close a repeated segment (its best
    token starts a new segment or ends the output). ``ban`` forbids closing it, so the
    model must extend or change the segment, for example with an occurrence index.
    """

    def __init__(self, tokenizer, mode: str) -> None:
        if mode not in REPEAT_MODES[1:]:
            raise ValueError(f"Unknown repeat mode: {mode}")
        marks = tokenizer.convert_tokens_to_ids(["<extra_id_0>", "<extra_id_2>"])
        self.starts = set(marks)
        self.closing = [*marks, tokenizer.eos_token_id]
        self.eos = tokenizer.eos_token_id
        self.mode = mode
        self.events = 0

    def __call__(self, input_ids: torch.LongTensor, scores: torch.FloatTensor):
        best = scores.argmax(dim=-1).tolist()
        for row, ids in enumerate(input_ids.tolist()):
            if not repeats_segment(ids, self.starts):
                continue
            if self.mode == "stop" and best[row] in self.closing:
                scores[row, :] = float("-inf")
                scores[row, self.eos] = 0.0
                self.events += 1
            elif self.mode == "ban":
                scores[row, self.closing] = float("-inf")
                self.events += best[row] in self.closing
        return scores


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
    constrained: bool = False,
    prefix: str = PREFIX,
    with_confidence: bool = False,
    repeat_mode: str = "off",
) -> tuple[list[str], dict, list[list[float]] | None]:
    """Generate one decoded target per example, in example order.

    Examples are batched by source length to limit padding. With ``constrained``, every
    quote is restricted to text of its own window (``vit5_constraint``); ``prefix`` is
    removed from each source to recover that text. The returned timing reports seconds,
    windows, and how many outputs reached ``max_new_tokens`` (possibly cut). Raises
    ``ValueError`` when a constrained source does not start with ``prefix``.

    With ``with_confidence``, one extra teacher-forced forward pass scores each generated
    token under the unconstrained model, and the third value holds per-field confidences
    (``vit5_examples.field_confidences``); otherwise it is ``None``. ``repeat_mode``
    selects ``SegmentRepeatGuard`` (``off``, ``stop`` or ``ban``); timing reports how
    often it acted.
    """
    model.eval()
    constraint = from_tokenizer(tokenizer) if constrained else None
    if repeat_mode not in REPEAT_MODES:
        raise ValueError(f"Unknown repeat mode: {repeat_mode}")
    guard = SegmentRepeatGuard(tokenizer, repeat_mode) if repeat_mode != "off" else None
    order = sorted(range(len(examples)), key=lambda i: len(examples[i].source))
    outputs: list[str] = [""] * len(examples)
    confidences: list[list[float]] = [[] for _ in examples]
    reached_limit = 0
    started = time.perf_counter()
    for begin in range(0, len(order), batch_size):
        indices = order[begin : begin + batch_size]
        batch = encode_sources(tokenizer, [examples[i] for i in indices], max_source)
        batch = {key: value.to(device) for key, value in batch.items()}
        options = {}
        if constraint is not None:
            sources = [examples[i].source for i in indices]
            if not all(source.startswith(prefix) for source in sources):
                raise ValueError("A constrained source lacks the task prefix")
            constraint.bind([source[len(prefix) :] for source in sources])
            options["prefix_allowed_tokens_fn"] = constraint
        if guard is not None:
            options["logits_processor"] = LogitsProcessorList([guard])
        with autocast(device, precision):
            generated = model.generate(
                **batch,
                max_new_tokens=max_new_tokens,
                num_beams=num_beams,
                do_sample=False,
                **options,
            )
        token_logprobs = None
        if with_confidence:
            with autocast(device, precision):
                logits = model(**batch, decoder_input_ids=generated[:, :-1]).logits
            token_logprobs = (
                torch.log_softmax(logits.float(), dim=-1)
                .gather(-1, generated[:, 1:].unsqueeze(-1))
                .squeeze(-1)
                .tolist()
            )
        for row, (index, ids) in enumerate(zip(indices, generated.tolist(), strict=True)):
            # ids[0] is the decoder start token; padding follows the end-of-sequence token.
            body = ids[1:]
            if tokenizer.eos_token_id in body:
                body = body[: body.index(tokenizer.eos_token_id)]
            else:
                body = [i for i in body if i != tokenizer.pad_token_id]
                reached_limit += 1
            outputs[index] = decode_ids(tokenizer, body)
            if token_logprobs is not None:
                confidences[index] = field_confidences(
                    tokenizer, body, token_logprobs[row][: len(body)]
                )
    seconds = time.perf_counter() - started
    timing = {
        "seconds": seconds,
        "windows": len(examples),
        "seconds_per_window": seconds / len(examples) if examples else 0.0,
        "outputs_at_token_limit": reached_limit,
        "repetitive_outputs": sum(is_repetitive(output) for output in outputs),
        "repeat_mode": repeat_mode,
        "repeat_guard_actions": guard.events if guard is not None else 0,
    }
    return outputs, timing, confidences if with_confidence else None
