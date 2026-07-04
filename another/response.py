from .status import Status


class Response():
    def __init__(self, data=None, status=Status.HTTP_200_OK, headers: dict = None) -> None:
        self.data = data
        self.status = status
        self.headers = headers or {}

    def __str__(self) -> str:
        return f"Response: {self.data} {self.status}"

    def __repr__(self) -> str:
        return f"Response: {self.data} {self.status}"
