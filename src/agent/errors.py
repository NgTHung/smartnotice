"""Name agent failures without repeating mail content, addresses or server text."""

from datetime import date


class AgentError(ValueError):
    """Stop the command with a message that is safe to show and log."""


class SourceUnavailable(AgentError):
    """End the current pass when the mail server is temporarily unavailable."""


class NotPaired(AgentError):
    """Report that this computer has no saved service pairing."""


class MailRejected(Exception):
    """Skip one message for the reason in `code`.

    A message that is not final gets another attempt in the next pass.
    """

    def __init__(self, code: str, *, final: bool = True):
        super().__init__(code)
        self.code = code
        self.final = final


class PassEnded(Exception):
    """Pause delivery with a safe code and the failed message's reference date, if known."""

    def __init__(self, code: str, reference_date: date | None = None):
        super().__init__(code)
        self.code = code
        self.reference_date = reference_date


class Unpaired(AgentError):
    """Require the computer to pair again after the service rejects its pairing."""
