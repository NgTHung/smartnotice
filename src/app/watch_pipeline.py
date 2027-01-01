"""Run BamiBERT locally on approved watcher inputs, without a network fallback."""

import os
from hashlib import sha256
from pathlib import Path

from smartnotice.agent.messages import MailUpload
from smartnotice.preprocessing.privacy import FILTER_VERSION
from smartnotice.preprocessing.text import segment_sentences
from smartnotice.schemas import Annotation, Notice

from .bamibert import _annotation
from .errors import InvalidInput
from .extraction import Extractor
from .model_processes import ModelProcesses


def load_watcher() -> Extractor:
    """Load both verified checkpoints once in the isolated model process."""
    from smartnotice.modeling.event_extractor import EventExtractor

    model = EventExtractor.load(
        Path(os.environ["SMARTNOTICE_WATCH_MODEL"]),
        device=os.getenv("SMARTNOTICE_WATCH_DEVICE", "cpu"),
    )

    def extract(notice: Notice) -> Annotation:
        output = model(notice.text, notice.reference_date)
        return _annotation(notice, output).model_copy(update={"annotator_id": "bamibert-local"})

    return extract


def watcher_from_env(timeout: int) -> ModelProcesses | None:
    """Enable one local model process only when a checkpoint directory is configured."""
    directory = os.getenv("SMARTNOTICE_WATCH_MODEL")
    if not directory:
        return None
    if not Path(directory).is_dir() or os.getenv("SMARTNOTICE_WATCH_DEVICE", "cpu") not in {
        "cpu",
        "cuda",
    }:
        raise ValueError("Check SMARTNOTICE_WATCH_MODEL and SMARTNOTICE_WATCH_DEVICE")
    return ModelProcesses(load_watcher, count=1, timeout=timeout)


def agent_notice(mail: MailUpload) -> Notice:
    """Identify the redacted snapshot by its UTF-8 digest. Never reconstruct MIME."""
    if (
        mail.filter_version != FILTER_VERSION
        or not mail.text.strip()
        or mail.stream.startswith("demo-")
    ):
        raise InvalidInput("Expected current mail filter and a nonempty message")
    digest = sha256(mail.text.encode()).hexdigest()
    return Notice(
        doc_id=digest[:20],
        raw_sha256=digest,
        source_type="email",
        source_ref=f"agent:{digest}",
        group_id=sha256(mail.stream.encode()).hexdigest()[:20],
        text=mail.text,
        reference_date=mail.reference_date,
        reference_date_origin="email_header" if mail.reference_date else "missing",
        sentences=segment_sentences(mail.text),
        redaction_count=mail.redaction_count,
        parser_warnings=mail.parser_warnings,
    )
