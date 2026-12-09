class Request:
    """The type of a handler's first argument. The engine never creates one."""

    params: dict[str, str]
