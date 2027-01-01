"""Deliver new mail in order and remember which messages are finished."""

from collections import Counter
from collections.abc import Callable

from .errors import MailRejected, SourceUnavailable
from .messages import MailUpload, prepare_upload
from .sources import MailItem, MailSource
from .state import AgentState


class ServiceRefused(Exception):
    """Report a message whose content the service will never accept."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def read_upload(item: MailItem, stream_key: bytes) -> MailUpload:
    """Prepare one message. Raise SourceUnavailable when reading it must be retried."""
    try:
        return prepare_upload(item.read(), stream_key)
    except MailRejected as exc:
        if exc.final:
            raise
        reason = f"Pass ended ({exc.code})"
        if item.filename is not None:
            reason += f" for {item.filename!r}. Move this file out of the folder to skip it"
        raise SourceUnavailable(reason) from None


def deliver(
    source: MailSource,
    state: AgentState,
    stream_key: bytes,
    send: Callable[[MailUpload], None],
    save: Callable[[], None],
    outcomes: Counter[str] | None = None,
) -> Counter[str]:
    """Send each unfinished message, oldest first, and count the outcomes by code.

    A message is finished once `send` returns, or once it is rejected for good.
    `save` runs after each finished message. Any other exception from `send` ends
    the pass, and the next pass starts with the same message. Pass a counter to
    retain outcomes even when delivery raises.
    """
    if outcomes is None:
        outcomes = Counter()
    for item in source.items():
        if item.key in state.finished:
            continue
        code = "sent"
        try:
            send(read_upload(item, stream_key))
        except MailRejected as exc:
            code = exc.code
        except ServiceRefused as exc:
            code = exc.code
        outcomes[code] += 1
        state.finished.add(item.key)
        save()
    return outcomes
