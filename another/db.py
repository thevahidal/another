def one(sql: str, *args: str):
    raise RuntimeError("db only works under the native engine: python -m another run module:app")


def all(sql: str, *args: str):
    raise RuntimeError("db only works under the native engine: python -m another run module:app")
