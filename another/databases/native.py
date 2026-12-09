from dataclasses import dataclass

MEMORY = ":memory:"


@dataclass(frozen=True)
class Native:
    """The database inside the engine, in one file. `Native(":memory:")` keeps nothing."""

    path: str = "another.data"

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path:
            raise ValueError("Native takes the path of a file, like 'blog.data'")

    def engine_arguments(self) -> dict:
        return {"database": f"native:{self.path}"}
