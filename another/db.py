def one(sql: str, *args):
    raise RuntimeError("db only works in a handler that the engine runs, not when you call the handler yourself")


def all(sql: str, *args):
    raise RuntimeError("db only works in a handler that the engine runs, not when you call the handler yourself")
