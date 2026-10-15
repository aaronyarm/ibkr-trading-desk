class DeskError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class GatewayUnreachable(DeskError):
    """The Gateway socket did not answer. Worth retrying while it logs in; a refused account is not."""
