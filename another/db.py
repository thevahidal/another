"""What a handler can ask the database. The compiler replaces these, so they never run."""

import annotationlib
import dataclasses
import functools
import re
import typing
from collections.abc import Iterable
from string.templatelib import Template
from typing import TYPE_CHECKING, Any, ClassVar, Self, dataclass_transform

NOT_IN_PYTHON = "only works in a handler that the engine runs, not when you call the handler yourself"


def one[T](row: type[T], query: Template) -> T:
    """Returns the only row, or answers 404 if there is none."""
    raise RuntimeError(f"one {NOT_IN_PYTHON}")


def maybe[T](row: type[T], query: Template) -> T | None:
    """Returns the only row, or None."""
    raise RuntimeError(f"maybe {NOT_IN_PYTHON}")


def many[T](row: type[T], query: Template) -> list[T]:
    raise RuntimeError(f"many {NOT_IN_PYTHON}")


def execute(query: Template | Iterable[Template]) -> int:
    """Returns the number of rows the statement changed, for each item of a generator together."""
    raise RuntimeError(f"execute {NOT_IN_PYTHON}")


def asc[T](column: T) -> T:
    """Sorts `order_by` upwards, which is the default."""
    raise RuntimeError(f"asc {NOT_IN_PYTHON}")


def desc[T](column: T) -> T:
    """Sorts `order_by` downwards."""
    raise RuntimeError(f"desc {NOT_IN_PYTHON}")


class Query[T]:
    """A table with conditions. Nothing runs until a call like `all()` ends it."""

    def filter(self, *conditions: bool) -> Self:
        """All conditions must hold. An `Optional` handler input that is None leaves its condition out."""
        raise RuntimeError(f"filter {NOT_IN_PYTHON}")

    def order_by(self, *columns: Any) -> Self:
        raise RuntimeError(f"order_by {NOT_IN_PYTHON}")

    def limit(self, count: int) -> Self:
        raise RuntimeError(f"limit {NOT_IN_PYTHON}")

    def offset(self, count: int) -> Self:
        raise RuntimeError(f"offset {NOT_IN_PYTHON}")

    def all(self) -> list[T]:
        raise RuntimeError(f"all {NOT_IN_PYTHON}")

    def first(self) -> T | None:
        raise RuntimeError(f"first {NOT_IN_PYTHON}")

    def count(self) -> int:
        raise RuntimeError(f"count {NOT_IN_PYTHON}")

    def update(self, **changes: Any) -> int:
        """Returns the number of changed rows. Needs a `filter` first."""
        raise RuntimeError(f"update {NOT_IN_PYTHON}")

    def delete(self) -> int:
        """Returns the number of deleted rows. Needs a `filter` first."""
        raise RuntimeError(f"delete {NOT_IN_PYTHON}")


@dataclass_transform()
@dataclasses.dataclass(frozen=True)
class Column:
    """The column's name in the table, if the attribute needs another name: `total: Annotated[int, Column("count")]`."""

    name: str


class Model:
    """A table. Each field is a column, and the class is a dataclass: `class User(Model): id: int`."""

    __table__: ClassVar[str]
    __key__: ClassVar[str]

    def __init_subclass__(cls, table: str | None = None, key: str = "id") -> None:
        taken = {name for name, value in vars(Model).items() if isinstance(value, classmethod)}
        for name in annotationlib.get_annotations(cls, format=annotationlib.Format.FORWARDREF):
            if name in taken:
                raise TypeError(
                    f"{cls.__name__}.{name} is a method of Model: name the attribute differently "
                    f"and keep the column, like `total: Annotated[int, Column({name!r})]`"
                )
        dataclasses.dataclass(cls)
        cls.__table__ = table or re.sub(r"(?<!^)(?=[A-Z])", "_", cls.__name__).lower() + "s"
        cls.__key__ = key

    @classmethod
    def get(cls, key: Any) -> Self:
        """The row with this primary key, or a 404."""
        raise RuntimeError(f"get {NOT_IN_PYTHON}")

    @classmethod
    def create(cls, **values: Any) -> Self:
        """Inserts a row and returns it. A column left out gets its default in the database."""
        raise RuntimeError(f"create {NOT_IN_PYTHON}")

    @classmethod
    def filter(cls, *conditions: bool) -> Query[Self]:
        raise RuntimeError(f"filter {NOT_IN_PYTHON}")

    @classmethod
    def order_by(cls, *columns: Any) -> Query[Self]:
        raise RuntimeError(f"order_by {NOT_IN_PYTHON}")

    @classmethod
    def limit(cls, count: int) -> Query[Self]:
        raise RuntimeError(f"limit {NOT_IN_PYTHON}")

    @classmethod
    def all(cls) -> list[Self]:
        raise RuntimeError(f"all {NOT_IN_PYTHON}")

    @classmethod
    def first(cls, *conditions: bool) -> Self | None:
        raise RuntimeError(f"first {NOT_IN_PYTHON}")

    @classmethod
    def count(cls, *conditions: bool) -> int:
        raise RuntimeError(f"count {NOT_IN_PYTHON}")


@functools.cache
def create_shape(model: type) -> type:
    """The fields a request needs to create a row: those of the model, with their checks, without an `int` key."""
    if not (isinstance(model, type) and issubclass(model, Model) and model is not Model):
        raise TypeError("Create takes a Model, like `Create[User]`")
    from .types import unwrap

    hints = typing.get_type_hints(model, include_extras=True)
    fields = []
    for field in dataclasses.fields(model):
        if field.name == model.__key__ and unwrap(hints[field.name])[0] is int:
            continue
        default = field.default if field.default is not dataclasses.MISSING else dataclasses.MISSING
        fields.append((field.name, hints[field.name], dataclasses.field(default=default) if default is not dataclasses.MISSING else dataclasses.field()))
    return dataclasses.make_dataclass(f"Create{model.__name__}", fields, module=model.__module__)


if TYPE_CHECKING:
    type Create[M] = M
else:

    class Create:
        """The body for creating a row of a model: `user: Create[User]`. Subclass it to change a field."""

        def __class_getitem__(cls, model: type) -> type:
            return create_shape(model)
