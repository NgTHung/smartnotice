"""Name agent failures without repeating mail content, addresses or server text."""


class AgentError(ValueError):
    """Stop the command with a message that is safe to show and log."""


class MailRejected(Exception):
    """Skip one message for the reason in `code`.

    A message that is not final gets another attempt in the next pass.
    """

    def __init__(self, code: str, *, final: bool = True):
        super().__init__(code)
        self.code = code
        self.final = final
