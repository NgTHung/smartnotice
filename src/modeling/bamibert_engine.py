"""Train a three-class sequence-pair classifier from a local BamiBERT checkpoint."""

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import perf_counter

import numpy as np
import torch
from smartnotice.modeling.applicability_metrics import LABELS
from transformers import AutoConfig, AutoModelForSequenceClassification, AutoTokenizer
from transformers.modeling_utils import PreTrainedModel


@dataclass(frozen=True)
class _EncodedPairs:
    input_ids: torch.Tensor
    attention_mask: torch.Tensor
    lengths: np.ndarray


class BamiEngine:
    """Tokenize and train BamiBERT pairs with a checked local RoBERTa checkpoint."""

    def __init__(
        self,
        checkpoint: Path,
        *,
        max_length: int = 128,
        batch_size: int = 32,
        device: str = "cuda",
    ) -> None:
        self._checkpoint = checkpoint.resolve(strict=True)
        if not self._checkpoint.is_dir():
            raise ValueError("BamiBERT checkpoint must be a local directory")
        if max_length < 8 or batch_size < 1:
            raise ValueError(
                "BamiBERT requires a token limit of at least 8 and a positive batch size"
            )
        self._device = torch.device(device)
        if self._device.type not in {"cpu", "cuda"}:
            raise ValueError("BamiBERT supports CPU and CUDA devices")
        if self._device.type == "cuda" and not torch.cuda.is_available():
            raise ValueError("CUDA was requested for BamiBERT but is unavailable")
        config = AutoConfig.from_pretrained(
            self._checkpoint, local_files_only=True, trust_remote_code=False
        )
        if config.model_type != "roberta":
            raise ValueError("BamiBERT requires a RoBERTa checkpoint")
        if max_length + config.pad_token_id >= config.max_position_embeddings:
            raise ValueError("BamiBERT token limit exceeds the checkpoint position budget")
        self._tokenizer = AutoTokenizer.from_pretrained(
            self._checkpoint, local_files_only=True, trust_remote_code=False, use_fast=True
        )
        if not self._tokenizer.is_fast or self._tokenizer.pad_token_id != config.pad_token_id:
            raise ValueError("BamiBERT requires a fast tokenizer with the checkpoint's padding ID")
        self._tokenizer.padding_side = "right"
        self._max_length = max_length
        self._batch_size = batch_size
        self._amp_dtype = torch.float32
        if self._device.type == "cuda":
            with torch.cuda.device(self._device):
                self._amp_dtype = (
                    torch.bfloat16
                    if torch.cuda.is_bf16_supported(including_emulation=False)
                    else torch.float16
                )

    def encode(self, contexts: list[str], profiles: list[str]) -> _EncodedPairs:
        """Cache paired token IDs on CPU and truncate context ahead of profile.

        Each context requires a matching profile. Raise ValueError when a
        profile leaves no room for context within the configured token limit.
        """
        if len(contexts) != len(profiles) or not contexts:
            raise ValueError("BamiBERT encoding requires a nonempty aligned pair list")
        profile_texts = list(dict.fromkeys(profiles))
        profile_tokens = self._tokenizer(
            profile_texts, add_special_tokens=False, truncation=False, verbose=False
        )["input_ids"]
        max_profile = self._max_length - self._tokenizer.num_special_tokens_to_add(pair=True) - 1
        if any(len(tokens) > max_profile for tokens in profile_tokens):
            raise ValueError("A BamiBERT profile exceeds the available token budget")
        shape = (len(contexts), self._max_length)
        input_ids = torch.empty(shape, dtype=torch.long)
        attention_mask = torch.empty(shape, dtype=torch.long)
        for first in range(0, len(contexts), 2048):
            end = first + 2048
            batch = self._tokenizer(
                contexts[first:end],
                profiles[first:end],
                max_length=self._max_length,
                truncation="only_first",
                padding="max_length",
                return_token_type_ids=False,
                return_tensors="pt",
            )
            input_ids[first:end] = batch["input_ids"]
            attention_mask[first:end] = batch["attention_mask"]
        return _EncodedPairs(input_ids, attention_mask, attention_mask.sum(dim=1).numpy())

    def _model(self, checkpoint: Path, *, allow_new_head: bool) -> PreTrainedModel:
        model, info = AutoModelForSequenceClassification.from_pretrained(
            checkpoint,
            num_labels=len(LABELS),
            id2label=dict(enumerate(LABELS)),
            label2id={label: number for number, label in enumerate(LABELS)},
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            attn_implementation="sdpa",
            output_loading_info=True,
        )
        missing = info["missing_keys"]
        if allow_new_head:
            missing = [name for name in missing if not name.startswith("classifier.")]
        if missing or info["mismatched_keys"] or info.get("error_msgs"):
            raise ValueError("BamiBERT checkpoint has incomplete or incompatible model weights")
        return model.to(self._device)

    @staticmethod
    def _indices(encoded: _EncodedPairs, indices: np.ndarray) -> np.ndarray:
        indices = np.asarray(indices)
        if indices.ndim != 1 or indices.dtype.kind not in "iu":
            raise ValueError("BamiBERT pair indices must be a one-dimensional integer array")
        if (indices < 0).any() or (indices >= len(encoded.lengths)).any():
            raise ValueError("BamiBERT pair indices are outside the encoded rows")
        return indices.astype(np.intp, copy=False)

    def _batch(self, encoded: _EncodedPairs, indices: np.ndarray) -> dict[str, torch.Tensor]:
        longest = int(encoded.lengths[indices].max())
        width = min(self._max_length, (longest + 7) // 8 * 8)
        return {
            "input_ids": encoded.input_ids[indices, :width].to(self._device),
            "attention_mask": encoded.attention_mask[indices, :width].to(self._device),
        }

    def fit(
        self,
        encoded: _EncodedPairs,
        labels: np.ndarray,
        indices: np.ndarray,
        *,
        encoder_layers: int,
        learning_rate: float,
        epochs: int,
        seed: int,
        on_epoch_end: Callable[[PreTrainedModel, int, float], None] | None = None,
    ) -> tuple[PreTrainedModel, dict]:
        """Fit the task head and the requested number of final encoder blocks.

        Labels index the applicability contract across all encoded rows.
        Indices select the fit rows. Return the model and recorded losses,
        elapsed seconds, parameter counts, and peak allocated CUDA bytes.
        The optional observer receives the model, one-based epoch, and fit loss.
        """
        indices = self._indices(encoded, indices)
        labels = np.asarray(labels)
        if (
            labels.shape != encoded.lengths.shape
            or labels.dtype.kind not in "iu"
            or (labels < 0).any()
            or (labels >= len(LABELS)).any()
        ):
            raise ValueError("BamiBERT labels must align with encoded rows and use contract IDs")
        if indices.size == 0 or epochs < 1 or not isfinite(learning_rate) or learning_rate <= 0:
            raise ValueError(
                "BamiBERT fit requires rows, positive epochs, and a positive learning rate"
            )
        torch.manual_seed(seed)
        rng = np.random.default_rng(seed)
        cuda = self._device.type == "cuda"
        if cuda:
            torch.cuda.synchronize(self._device)
            torch.cuda.reset_peak_memory_stats(self._device)
        started = perf_counter()
        model = self._model(self._checkpoint, allow_new_head=True)
        blocks = model.base_model.encoder.layer
        if not 0 <= encoder_layers <= len(blocks):
            raise ValueError("BamiBERT encoder layer count is outside the checkpoint depth")
        model.base_model.requires_grad_(False)
        unfrozen = blocks[len(blocks) - encoder_layers :]
        for block in unfrozen:
            block.requires_grad_(True)
        trainable = [parameter for parameter in model.parameters() if parameter.requires_grad]
        optimizer = torch.optim.AdamW(trainable, lr=learning_rate, weight_decay=0.01, fused=cuda)
        scaler = torch.amp.GradScaler("cuda", enabled=cuda and self._amp_dtype == torch.float16)
        losses = []
        evaluation_seconds = 0.0
        for epoch in range(1, epochs + 1):
            model.train()
            model.base_model.eval()
            for block in unfrozen:
                block.train()
            order = rng.permutation(indices)
            batches = []
            for first in range(0, len(order), self._batch_size * 8):
                bucket = order[first : first + self._batch_size * 8]
                bucket = bucket[np.argsort(encoded.lengths[bucket], kind="stable")]
                batches.extend(
                    bucket[start : start + self._batch_size]
                    for start in range(0, len(bucket), self._batch_size)
                )
            rng.shuffle(batches)
            epoch_loss = torch.zeros((), device=self._device)
            for selection in batches:
                expected = torch.as_tensor(labels[selection], dtype=torch.long, device=self._device)
                optimizer.zero_grad(set_to_none=True)
                with torch.autocast(self._device.type, dtype=self._amp_dtype, enabled=cuda):
                    loss = model(**self._batch(encoded, selection), labels=expected).loss
                scaler.scale(loss).backward()
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(trainable, 1.0)
                scaler.step(optimizer)
                scaler.update()
                epoch_loss += loss.detach() * len(selection)
            average = epoch_loss.item() / len(indices)
            if not isfinite(average):
                raise ValueError("BamiBERT fit produced a nonfinite epoch loss")
            losses.append(average)
            if on_epoch_end is not None:
                evaluation_started = perf_counter()
                on_epoch_end(model, epoch, average)
                evaluation_seconds += perf_counter() - evaluation_started
        return model, {
            "fit_seconds": perf_counter() - started - evaluation_seconds,
            "epoch_evaluation_seconds": evaluation_seconds,
            "epoch_losses": losses,
            "training_pairs": len(indices),
            "trainable_parameters": sum(parameter.numel() for parameter in trainable),
            "total_parameters": sum(parameter.numel() for parameter in model.parameters()),
            "peak_cuda_memory_bytes": torch.cuda.max_memory_allocated(self._device)
            if cuda
            else None,
            "mixed_precision": str(self._amp_dtype).removeprefix("torch."),
            "optimizer": "AdamW",
            "weight_decay": 0.01,
            "gradient_clip_norm": 1.0,
        }

    @torch.inference_mode()
    def predict(
        self,
        model: PreTrainedModel,
        encoded: _EncodedPairs,
        indices: np.ndarray,
        *,
        return_logits: bool = False,
    ) -> np.ndarray:
        """Return probabilities or raw logits in the requested row and label order."""
        indices = self._indices(encoded, indices)
        probabilities = np.empty((len(indices), len(LABELS)), dtype=np.float32)
        order = np.argsort(encoded.lengths[indices], kind="stable")
        model.eval()
        batch_size = 2 * self._batch_size
        for first in range(0, len(order), batch_size):
            rows = order[first : first + batch_size]
            with torch.autocast(
                self._device.type, dtype=self._amp_dtype, enabled=self._device.type == "cuda"
            ):
                logits = model(**self._batch(encoded, indices[rows])).logits.float()
            outputs = logits if return_logits else logits.softmax(dim=-1)
            probabilities[rows] = outputs.cpu().numpy()
        if not np.isfinite(probabilities).all():
            raise ValueError("BamiBERT predicted nonfinite scores")
        return probabilities

    def save(self, model: PreTrainedModel, output: Path) -> None:
        """Save the full fine-tuned model as safetensors with its tokenizer."""
        output.mkdir(parents=True, exist_ok=False)
        model.save_pretrained(output, safe_serialization=True)
        self._tokenizer.save_pretrained(output)

    def load(self, checkpoint: Path) -> PreTrainedModel:
        """Load a saved model with its original weights and canonical label mapping."""
        checkpoint = checkpoint.resolve(strict=True)
        if not checkpoint.is_dir():
            raise ValueError("Saved BamiBERT model must be a local directory")
        config = AutoConfig.from_pretrained(
            checkpoint, local_files_only=True, trust_remote_code=False
        )
        if config.model_type != "roberta" or config.id2label != dict(enumerate(LABELS)):
            raise ValueError("Saved BamiBERT model requires the applicability label order")
        return self._model(checkpoint, allow_new_head=False)
