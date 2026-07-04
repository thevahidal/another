class HTTPException(Exception):
    def __init__(self, status: int, message: str = None) -> None:
        self.status = status
        self.message = message or "Error"
        super().__init__(self.message)
