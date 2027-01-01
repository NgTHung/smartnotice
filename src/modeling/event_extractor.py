"""Extract SmartNotice events using the two trained BamiBERT stages.

Adapted from tools/run_action_conditioned.py at commit
fc71355199423ffe59d22fcaf18cd2bd089db263 by TNhPhat.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass
from datetime import date
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING

from smartnotice.preprocessing.dates import normalize_time_evidence
from smartnotice.preprocessing.text import segment_sentences

if TYPE_CHECKING:
    import torch
    from tokenizers import Tokenizer
    from torch import Tensor, nn

CHECKPOINT = {
    "span.pt": "2aeb31e69a949f93ffdccc38a7b3a2be91e0310d9ec2e243b348fb26e083fcbc",
    "role.pt": "b3af2989bbcaf1c33aa249fae2253012c5b219814bb3f3cfaea6d2a0981e0da9",
    "run.json": "460d4d58295ef5a2cf45442601686c06b5e11f4234e31fff1e8e356d8aae3ba2",
    "bamibert/config.json": "353049455318fb3fcdc42f4e275211834809143eeb67b5728d4eff556be05d5f",
    "bamibert/tokenizer.json": "183448efae14b63980e4000b292eee87a60459e2fd8190d5969691512cdb5fe6",
}

_TYPES = ("ACTION", "TIME", "AUDIENCE", "CONDITION", "CHANNEL", "DOCUMENT")
_TIME_ROLES = ("START", "DEADLINE", "EVENT_TIME")
_ROLES = (*_TIME_ROLES, *_TYPES[2:])
_WIDTH = 64
_SCORE_FLOOR = 0.10
_BATCH_SIZE = 8
# The service rejects larger notices. Skip role scoring so it can reject them within its timeout.
_MAX_ACTIONS_FOR_ROLE = 60

type _Offset = tuple[int, int]
type _Span = tuple[int, int, str]
type _Link = tuple[_Span, _Span, str]


def _actions(spans: Set[_Span]) -> list[_Span]:
    return sorted(span for span in spans if span[2] == "ACTION")


def _validate_span(span: _Span, text_length: int) -> None:
    start, end, label = span
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= text_length
        or label not in _TYPES
    ):
        raise ValueError("Invalid BamiBERT evidence")


def _span_payload(text: str, span: _Span) -> dict:
    start, end, label = span
    return {"start": start, "end": end, "label": label, "text": text[start:end]}


def build_payload(
    text: str, reference_date: date | None, spans: Set[_Span], links: Set[_Link]
) -> dict:
    """Return one event per ACTION with half-open Python offsets into text.

    Links can supply argument spans beyond the first-stage spans. Omit arguments
    with competing roles for the same action. TIME arguments include an ISO date
    when their text and the optional reference date resolve to a single date.
    Other arguments use their span label as the role and have no inferred date.
    Raise ValueError for invalid offsets, span labels, link endpoints or roles.
    """
    for span in spans:
        _validate_span(span, len(text))

    roles_by_action = defaultdict(lambda: defaultdict(set))
    for action, argument, role in links:
        _validate_span(action, len(text))
        _validate_span(argument, len(text))
        label = argument[2]
        allowed_roles = _TIME_ROLES if label == "TIME" else (label,)
        if (
            action not in spans
            or action[2] != "ACTION"
            or label == "ACTION"
            or role not in allowed_roles
        ):
            raise ValueError("Invalid BamiBERT evidence")
        roles_by_action[action][argument].add(role)

    events = []
    for action in _actions(spans):
        arguments = []
        for argument, roles in sorted(roles_by_action[action].items()):
            if len(roles) != 1:
                continue
            item = _span_payload(text, argument)
            role = next(iter(roles))
            normalized, inferred = None, False
            if argument[2] == "TIME":
                normalized, inferred = normalize_time_evidence(item["text"], reference_date)
            item.update(
                role=role,
                date=normalized.isoformat() if normalized else None,
                inferred_year=inferred,
            )
            arguments.append(item)
        events.append({"action": _span_payload(text, action), "arguments": arguments})
    return {"events": events}


@dataclass(slots=True)
class _Window:
    token_ids: list[int]
    offsets: list[_Offset]
    sentences: list[int]


@dataclass(slots=True)
class _TokenizedNotice:
    token_ids: list[int]
    offsets: list[_Offset]
    sentence_starts: list[int]
    windows: list[_Window]


@dataclass(slots=True)
class _Example:
    window: _Window
    action: _Span | None = None
    query: Sequence[int] = ()
    origin: int | None = None


def _windows(text: str, tokenizer: Tokenizer) -> _TokenizedNotice:
    encoding = tokenizer.encode(text, add_special_tokens=False)
    token_ids = encoding.ids
    sentences = segment_sentences(text)
    sentence_starts = [sentence.start for sentence in sentences]
    offsets = []
    sentence_ids = []
    for start, end in encoding.offsets:
        while start < end and text[start].isspace():
            start += 1
        while start < end and text[end - 1].isspace():
            end -= 1
        offsets.append((start, end))
        sid = bisect_right(sentence_starts, start) - 1
        sentence_ids.append(sid if start < end and sid >= 0 and end <= sentences[sid].end else -100)

    windows = []
    for start in range(0, len(offsets), 128):
        end = start + 192
        windows.append(_Window(token_ids[start:end], offsets[start:end], sentence_ids[start:end]))
        if end >= len(offsets):
            break
    return _TokenizedNotice(token_ids, offsets, sentence_starts, windows)


def _overlaps(start: int, end: int, action: _Span) -> bool:
    return start < end and start < action[1] and action[0] < end


def _examples(
    notice: _TokenizedNotice, actions: Sequence[_Span] | None = None
) -> Iterator[_Example]:
    if actions is None:
        yield from (_Example(window) for window in notice.windows)
        return

    for action in actions:
        query = [
            token
            for token, (start, end) in zip(notice.token_ids, notice.offsets, strict=True)
            if _overlaps(start, end, action)
        ][:48]
        origin = bisect_right(notice.sentence_starts, action[0]) - 1
        yield from (_Example(window, action, query, origin) for window in notice.windows)


def _boundary_model(encoder: nn.Module, labels: int) -> nn.Module:
    import torch
    from torch import nn
    from torch.nn import functional as F

    class BoundaryModel(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.encoder = encoder
            hidden = encoder.config.hidden_size
            self.distance = nn.Embedding(35, hidden)
            nn.init.zeros_(self.distance.weight)
            self.start = nn.Linear(hidden, 32)
            self.end = nn.Linear(hidden, 32)
            self.weight = nn.Parameter(torch.empty(labels, 33, 33))
            nn.init.normal_(self.weight, std=0.02)
            self.bias = nn.Parameter(torch.full((labels,), -3.0))

        def forward(self, ids: Tensor, indices: Tensor, relative: Tensor, marked: Tensor) -> Tensor:
            embedded = self.encoder.get_input_embeddings()(ids)
            hidden = self.encoder(
                inputs_embeds=embedded + self.distance(marked), attention_mask=ids.ne(1)
            ).last_hidden_state
            context = hidden.gather(1, indices.unsqueeze(-1).expand(-1, -1, hidden.size(-1)))
            context = context + self.distance(relative)
            left = F.pad(self.start(context).tanh(), (0, 1), value=1)
            right = F.pad(self.end(context).tanh(), (0, 1), value=1)
            return (
                torch.einsum("bix,lxy,bjy->blij", left, self.weight, right).float()
                + self.bias[None, :, None, None]
            )

    return BoundaryModel()


def _batch(
    examples: Sequence[_Example], device: torch.device
) -> tuple[tuple[Tensor, Tensor, Tensor, Tensor], Tensor]:
    import torch

    ids, indices, relative, marked = [], [], [], []
    for example in examples:
        window, action, origin = example.window, example.action, example.origin
        prefix = [0, *example.query, 2, 2] if action is not None else [0]
        ids.append(prefix + window.token_ids + [2])
        indices.append(list(range(len(prefix), len(prefix) + len(window.token_ids))))
        relative.append(
            [
                min(15, max(-15, sid - origin)) + 16 if origin is not None else 0
                for sid in window.sentences
            ]
        )
        marked.append(
            [0] * len(prefix)
            + [
                33 if action is not None and _overlaps(a, b, action) else 0
                for a, b in window.offsets
            ]
            + [0]
        )

    def pad(rows: Sequence[list[int]], value: int) -> Tensor:
        width = max(map(len, rows))
        return torch.tensor([row + [value] * (width - len(row)) for row in rows], device=device)

    sentences = pad([example.window.sentences for example in examples], -100)
    positions = torch.arange(sentences.size(1), device=device)
    delta = positions[None, :] - positions[:, None]
    mask = (
        (sentences[:, :, None] == sentences[:, None, :])
        & (sentences[:, :, None] >= 0)
        & (delta >= 0)
        & (delta < _WIDTH)
    )
    return (pad(ids, 1), pad(indices, 0), pad(relative, 0), pad(marked, 0)), mask


def _scores(
    model: nn.Module,
    examples: Iterator[_Example],
    labels: Sequence[str],
    device: torch.device,
) -> Iterator[tuple[_Span | None, _Span, float]]:
    import torch

    for batch in batched(examples, _BATCH_SIZE):
        inputs, mask = _batch(batch, device)
        with torch.autocast(device.type, enabled=device.type == "cuda"):
            logits = model(*inputs)
        scores = logits.sigmoid().masked_fill(~mask[:, None], 0)
        size = scores.size(2)
        top_values, top_positions = scores.flatten(2).topk(min(24, size**2), dim=2)
        for example, values_by_label, positions_by_label in zip(
            batch, top_values.tolist(), top_positions.tolist(), strict=True
        ):
            offsets = example.window.offsets
            for label, values, locations in zip(
                labels, values_by_label, positions_by_label, strict=True
            ):
                for score, position in zip(values, locations, strict=True):
                    if score < _SCORE_FLOOR:
                        break
                    start, end = divmod(position, size)
                    yield example.action, (offsets[start][0], offsets[end][1], label), score


class EventExtractor:
    """Run the trained span and role models over prepared notice text."""

    checkpoint: str

    def __init__(
        self,
        checkpoint: str,
        tokenizer: Tokenizer,
        models: tuple[nn.Module, nn.Module],
        cuts: tuple[dict[str, float], dict[str, float]],
        device: torch.device,
    ) -> None:
        """Keep the loaded models, per-label cutoffs, and device for inference."""
        self.checkpoint = checkpoint
        self._tokenizer = tokenizer
        self._span_model, self._role_model = models
        self._span_cuts, self._role_cuts = cuts
        self._device = device

    @classmethod
    def load(cls, directory: Path, device: str = "cuda") -> EventExtractor:
        """Load local BamiBERT files on the given PyTorch device.

        The checkpoint ID is the first 12 hex digits of the verified role weight
        hash. Raise ValueError for changed files or FileNotFoundError for missing files.
        """
        for filename, expected in CHECKPOINT.items():
            with (directory / filename).open("rb") as file:
                actual = hashlib.file_digest(file, "sha256").hexdigest()
            if actual != expected:
                raise ValueError(f"Checkpoint SHA-256 mismatch for {filename}")

        import torch
        from tokenizers import Tokenizer
        from transformers import AutoConfig, AutoModel

        config = AutoConfig.from_pretrained(
            directory / "bamibert" / "config.json", local_files_only=True
        )
        tokenizer = Tokenizer.from_file(str(directory / "bamibert" / "tokenizer.json"))
        tokenizer.no_truncation()
        tokenizer.no_padding()
        run = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        span_cuts = {label: run["span_cuts"][label] for label in _TYPES}
        role_cuts = {label: run["role_cuts"][label] for label in _ROLES}
        model_device = torch.device(device)

        def load_model(filename: str, labels: Sequence[str]) -> nn.Module:
            encoder = AutoModel.from_config(config, add_pooling_layer=False)
            model = _boundary_model(encoder, len(labels))
            model.load_state_dict(
                torch.load(directory / filename, map_location="cpu", weights_only=True)
            )
            return model.to(model_device).eval()

        return cls(
            CHECKPOINT["role.pt"][:12],
            tokenizer,
            (load_model("span.pt", _TYPES), load_model("role.pt", _ROLES)),
            (span_cuts, role_cuts),
            model_device,
        )

    def __call__(self, text: str, reference_date: date | None) -> dict:
        """Return events with half-open Python offsets into text as supplied.

        The optional reference date supplies the year for TIME spans that omit it.
        Notices with more than 60 predicted ACTION spans receive no arguments.
        """
        import torch

        notice = _windows(text, self._tokenizer)
        with torch.inference_mode():
            # A key passes its cutoff if any overlapping window reaches it.
            spans = {
                span
                for _, span, score in _scores(
                    self._span_model, _examples(notice), _TYPES, self._device
                )
                if score >= self._span_cuts[span[2]]
            }
            actions = _actions(spans)
            if len(actions) > _MAX_ACTIONS_FOR_ROLE:
                return build_payload(text, reference_date, spans, set())
            links = {
                (action, (start, end, "TIME" if role in _TIME_ROLES else role), role)
                for action, (start, end, role), score in _scores(
                    self._role_model, _examples(notice, actions), _ROLES, self._device
                )
                if action is not None and score >= self._role_cuts[role]
            }
        return build_payload(text, reference_date, spans, links)
