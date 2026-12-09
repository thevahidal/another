from dataclasses import dataclass


@dataclass(frozen=True)
class Postgres:
    """A Postgres server. `pool` is the connections each worker keeps."""

    url: str
    pool: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.url, str) or not self.url.startswith(("postgres://", "postgresql://")):
            raise ValueError("Postgres takes a url like 'postgresql://user:password@host/name'")
        if type(self.pool) is not int or self.pool < 1:
            raise ValueError("the pool of Postgres must be a whole number of at least 1")

    def engine_arguments(self) -> dict:
        return {"database": self.url, "pool": self.pool}
