"""Puts the rows of data.py into Postgres, or into a native database file."""

import csv
import io
import json
import os
import subprocess
import sys

import data


def csv_text(rows) -> str:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue()


def postgres(container: str, user: str = "bench") -> None:
    def psql(sql: str, stdin: str | None = None) -> None:
        subprocess.run(["docker", "exec", "-i", container, "psql", "-U", user, "-v", "ON_ERROR_STOP=1", "-c", sql],
                       input=stdin, text=True, check=True, capture_output=True)

    schema = open(os.path.join(os.path.dirname(__file__), "schema.sql")).read()
    subprocess.run(["docker", "exec", "-i", container, "psql", "-U", user, "-v", "ON_ERROR_STOP=1"], input=schema, text=True, check=True, capture_output=True)
    psql("copy posts (id, author_name, title, tag, body) from stdin csv", csv_text(data.posts()))
    psql("copy comments (id, post_id, author, text) from stdin csv", csv_text(data.comments()))
    psql("select setval(pg_get_serial_sequence('posts', 'id'), (select max(id) from posts)), "
         "setval(pg_get_serial_sequence('comments', 'id'), (select max(id) from comments))")
    psql("analyze")


def native(path: str) -> None:
    """Writes the log file directly: the tables, then the rows in commits of 500."""
    os.environ["BLOG_DATABASE"] = f"native:{path}"
    sys.path.insert(0, os.path.dirname(__file__))
    from another import migrate
    from another.compiler import compile_app

    import another_app

    if os.path.exists(path):
        os.remove(path)
    ir = compile_app(another_app.app)
    changes, _ = migrate.plan(migrate.wanted(ir), migrate.present(f"native:{path}"))
    migrate.apply(f"native:{path}", changes)

    def value(item):
        return {"Int": item} if isinstance(item, int) else {"Text": item}

    with open(path, "a") as log:
        for table, rows in (("posts", data.posts()), ("comments", data.comments())):
            batch = []
            for row in rows:
                batch.append({"Insert": {"table": table, "row": [value(item) for item in row]}})
                if len(batch) == 500:
                    log.write(json.dumps({"changes": batch}) + "\n")
                    batch = []
            if batch:
                log.write(json.dumps({"changes": batch}) + "\n")


if __name__ == "__main__":
    {"postgres": postgres, "native": native}[sys.argv[1]](*sys.argv[2:])
