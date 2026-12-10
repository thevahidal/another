FROM python:3.14-slim
ARG ANOTHER="another another-engine"
COPY wheels /wheels
RUN pip install --no-cache-dir $ANOTHER fastapi starlette flask django uvicorn granian hypercorn gunicorn \
    asyncpg "psycopg[binary,pool]" pydantic && pip freeze > /versions.txt
WORKDIR /app
COPY *.py schema.sql /app/
COPY django_blog /app/django_blog
