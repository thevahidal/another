"""Turns the output of run.py into website/src/data/blog-benchmark.json.

    python bench/blog/run.py > run.txt && python bench/blog/publish.py run.txt
"""

import json
import os
import sys

text = open(sys.argv[1]).read()
run = json.loads(text[text.index("\n{") + 1 :])
versions = dict(line.split("==") for line in run["versions"] if "==" in line)
names = ["another", "another-engine", "fastapi", "starlette", "flask", "django", "uvicorn", "granian", "hypercorn", "gunicorn", "asyncpg", "psycopg"]
results = {}
for name, values in run["results"].items():
    results[name] = {key: {metric: round(number, 2 if metric.endswith("ms") else 1) for metric, number in value.items()} if isinstance(value, dict) else round(value)
                     for key, value in values.items()}
data = {
    "source": os.environ.get("BENCH_SOURCE", "a local machine"),
    "cpus": run["cpus_per_container"], "duration_s": run["duration_s"], "runs": run["runs"], "connections": run["connections"],
    "versions": {name: versions[name.replace("another-engine", "another-engine")] for name in names if name in versions or name.lower() in versions},
    "results": results,
}
path = os.path.join(os.path.dirname(__file__), "..", "..", "website", "src", "data", "blog-benchmark.json")
json.dump(data, open(path, "w"), indent=1)
print(f"{len(results)} contenders written to {os.path.normpath(path)}")
