from dataclasses import dataclass

from another import Another, Status
from another.testclient import TestClient


@dataclass
class PostId:
    user_id: str
    post_id: str


def build_app():
    app = Another()

    @app.get("/users/{id}")
    def get_user(id: str) -> str:
        return id

    @app.get("/users/{user_id}/posts/{post_id}")
    def get_post(user_id: str, post_id: str) -> PostId:
        return PostId(user_id, post_id)

    return app


def test_path_param_is_captured():
    client = TestClient(build_app())
    response = client.get("/users/42")

    assert response.status_code == Status.HTTP_200_OK
    assert response.json() == "42"


def test_multiple_path_params_are_captured():
    client = TestClient(build_app())
    response = client.get("/users/7/posts/99")

    assert response.status_code == Status.HTTP_200_OK
    assert response.json() == {"user_id": "7", "post_id": "99"}


def test_unknown_route_returns_404():
    client = TestClient(build_app())
    response = client.get("/does-not-exist")

    assert response.status_code == Status.HTTP_404_NOT_FOUND


def test_known_path_wrong_method_returns_405():
    client = TestClient(build_app())
    response = client.post("/users/42")

    assert response.status_code == Status.HTTP_405_METHOD_NOT_ALLOWED


def test_trailing_newline_does_not_match():
    app = Another()

    @app.get("/hello")
    def hello() -> None:
        return

    assert TestClient(app).get("/hello\n").status_code == Status.HTTP_404_NOT_FOUND
