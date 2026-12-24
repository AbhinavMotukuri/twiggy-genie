class ServiceError(Exception):
    """A business-rule failure with a machine-readable code.

    REST turns it into an HTTP error; MCP turns it into a tool error the
    model can read and react to.
    """

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_dict(self) -> dict:
        return {"error": self.code, "message": self.message}
