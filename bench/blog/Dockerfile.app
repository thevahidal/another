FROM python:3.14-slim
RUN pip install --no-cache-dir another another-engine fastapi starlette flask django uvicorn granian hypercorn gunicorn \
    asyncpg "psycopg[binary,pool]" pydantic && pip freeze > /versions.txt
WORKDIR /app
COPY *.py schema.sql /app/
COPY django_blog /app/django_blog
