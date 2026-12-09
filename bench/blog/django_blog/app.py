import json
import os

from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.http import JsonResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

if not settings.configured:
    size = int(os.environ.get("BLOG_POOL", "2"))
    settings.configure(
        DEBUG=False, SECRET_KEY="bench", ALLOWED_HOSTS=["*"], ROOT_URLCONF=__name__, MIDDLEWARE=[], INSTALLED_APPS=[],
        DATABASES={"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "bench", "CONN_MAX_AGE": None,
                               "OPTIONS": {"pool": {"min_size": size, "max_size": size}}, "USER": "bench", "PASSWORD": "bench", "HOST": os.environ.get("BLOG_HOST", "db")}},
    )

from django.db import connection  # noqa: E402

POST = "select id, author_name, title, tag, body from posts"


def error(status, message):
    return JsonResponse({"detail": message}, status=status)


def rows(sql, params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        names = [column.name for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


def posts(request):
    try:
        limit, offset = int(request.GET.get("limit", 20)), int(request.GET.get("offset", 0))
    except ValueError:
        return error(422, "Invalid input")
    if not 1 <= limit <= 50:
        return error(422, "Invalid input")
    tag = request.GET.get("tag")
    return JsonResponse(rows(f"{POST} where (%s::text is null or tag = %s) order by id desc limit %s offset %s", [tag, tag, limit, offset]), safe=False)


def post_page(request, id):
    post = rows(f"{POST} where id = %s", [id])
    if not post:
        return error(404, "Post not found")
    return JsonResponse({"post": post[0], "comments": rows("select id, post_id, author, text from comments where post_id = %s order by id limit 20", [id])})


@csrf_exempt
def add_comment(request):
    header = request.headers.get("authorization")
    if header is None:
        return error(401, "Bearer token required")
    if header != "Bearer bench-token":
        return error(401, "Bad token")
    try:
        body = json.loads(request.body)
        post_id, author, text = int(body["post_id"]), str(body["author"]), str(body["text"])
    except (ValueError, KeyError, TypeError):
        return error(422, "Invalid input")
    if not 1 <= len(text) <= 500:
        return error(422, "Invalid input")
    if not rows("select 1 from posts where id = %s", [post_id]):
        return error(404, "Post not found")
    row = rows("insert into comments (post_id, author, text) values (%s, %s, %s) returning id, post_id, author, text", [post_id, author, text])[0]
    return JsonResponse(row, status=201)


urlpatterns = [path("posts", posts), path("posts/<int:id>", post_page), path("comments", add_comment)]
application = get_wsgi_application()
