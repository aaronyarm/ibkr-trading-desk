class DeskError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class GatewayUnreachable(DeskError):
    """The Gateway socket did not answer. Worth retrying while it logs in; a refused account is not."""


class NeedsCheck(DeskError):
    """An exit or stop key that waits for the trader to check IBKR. Sent again with these symbols
    in `checked`, it goes out."""

    def __init__(self, symbols: list[str], message: str):
        super().__init__(message)
        self.symbols = symbols
