import pytest

from another import Another
from another.databases.postgres import Postgres
from another.db import many
from another.engine import InProcessEngine


@pytest.mark.parametrize("url, pool", [("mysql://x/y", 2), ("", 2), (None, 2), ("postgresql://x/y", 0), ("postgresql://x/y", "2")])
def test_bad_postgres_settings(url, pool):
    with pytest.raises(ValueError):
        Postgres(url, pool)


def test_postgres_hands_its_settings_to_the_engine():
    assert Postgres("postgresql://x/y", pool=4).engine_arguments() == {"database": "postgresql://x/y", "pool": 4}
    assert Postgres("postgres://x/y").pool == 2


def test_an_app_with_queries_needs_a_database():
    app = Another()

    @app.get("/{id}")
    def read(id: int) -> list[int]:
        return many(int, t"select {id}")

    with pytest.raises(ValueError, match="no database: pass database=Postgres"):
        InProcessEngine(app)

