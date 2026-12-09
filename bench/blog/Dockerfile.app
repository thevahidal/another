FROM python:3.14-slim
ARG PACKAGES
RUN pip install --no-cache-dir $PACKAGES && pip freeze > /versions.txt
WORKDIR /app
COPY another_app.py fastapi_app.py starlette_app.py flask_app.py /app/
COPY django_blog /app/django_blog
