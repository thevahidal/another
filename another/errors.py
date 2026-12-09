class HTTPError(Exception):
    """Ends a handler with `{"error": message}`. Without a message it is the standard phrase."""

    def __init__(self, status: int, message: str | None = None) -> None:
        self.status = status
        self.message = message
        super().__init__(status, message)

    def __init_subclass__(cls) -> None:
        """A subclass that only sets `status` takes just a message."""
        if "status" in cls.__dict__ and "__init__" not in cls.__dict__:
            cls.__init__ = lambda self, message=None: HTTPError.__init__(self, cls.status, message)


class BadRequest(HTTPError):
    status = 400

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)


class Unauthorized(HTTPError):
    status = 401

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)


class Forbidden(HTTPError):
    status = 403

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)


class NotFound(HTTPError):
    status = 404

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)


class Conflict(HTTPError):
    status = 409

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)


class Unprocessable(HTTPError):
    status = 422

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)


class TooManyRequests(HTTPError):
    status = 429

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self.status, message)
