from functools import partial


class HTTPException(Exception):
    def __init__(self, status: int, message: str = None) -> None:
        self.status = status
        self.message = message or "Error"
        super().__init__(self.message)


class CompileError(Exception):
    def __init__(self, file: str, line: int, reason: str) -> None:
        self.file = file
        self.line = line
        self.reason = reason
        super().__init__(f"{file}:{line}: {reason}")


def error_at(target, reason: str) -> CompileError:
    if isinstance(target, partial):
        target = target.func
    code = getattr(target, "__code__", None) or getattr(type(target).__call__, "__code__", None)
    if code is None:
        return CompileError("<unknown>", 0, reason)
    return CompileError(code.co_filename, code.co_firstlineno, reason)
