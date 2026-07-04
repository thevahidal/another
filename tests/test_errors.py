import logging

from another import Another, HTTPException, Request, Response, Status
from another.testclient import TestClient


def test_unhandled_exception_returns_500_and_is_logged(caplog):
    app = Another()

    @app.get("/boom")
    def handler(req: Request):
        raise ValueError("kaboom")

    client = TestClient(app)

    with caplog.at_level(logging.ERROR, logger="another"):
        response = client.get("/boom")

    assert response.status_code == Status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "Unhandled exception" in caplog.text


def test_handler_raising_http_exception_returns_its_status():
    app = Another()

    @app.get("/teapot")
    def handler(req: Request):
        raise HTTPException(418, "I'm a teapot")

    client = TestClient(app)
    response = client.get("/teapot")

    assert response.status_code == 418
    assert response.json() == {"error": "I'm a teapot"}
