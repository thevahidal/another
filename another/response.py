from .status import Status


class Response:
    def __init__(self, data=None, status: int = Status.HTTP_200_OK, headers: dict | None = None) -> None:
        self.data = data
        self.status = status
        self.headers = headers or {}
