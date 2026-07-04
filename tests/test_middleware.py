from another import Another, Request, Response, Status
from another.testclient import TestClient


def test_middlewares_run_in_registration_order_and_can_modify_request():
    app = Another()
    calls = []

    @app.use()
    def first(req: Request):
        calls.append("first")
        req.query["order"] = "first"
        return req

    @app.use()
    def second(req: Request):
        calls.append("second")
        req.query["order"] = "second"
        return req

    @app.get("/route")
    def handler(req: Request):
        return Response({"order": req.query["order"]}, status=Status.HTTP_200_OK)

    client = TestClient(app)
    response = client.get("/route")

    assert calls == ["first", "second"]
    assert response.json() == {"order": "second"}


def test_middleware_can_short_circuit_with_a_response():
    app = Another()
    handler_called = []

    @app.use()
    def auth_guard(req: Request):
        return Response({"error": "unauthorized"}, status=Status.HTTP_401_UNAUTHORIZED)

    @app.get("/protected")
    def handler(req: Request):
        handler_called.append(True)
        return Response({"message": "secret"}, status=Status.HTTP_200_OK)

    client = TestClient(app)
    response = client.get("/protected")

    assert response.status_code == Status.HTTP_401_UNAUTHORIZED
    assert handler_called == []


def test_async_middleware_is_supported():
    app = Another()

    @app.use()
    async def logging_middleware(req: Request):
        return req

    @app.get("/route")
    async def handler(req: Request):
        return Response({"message": "ok"}, status=Status.HTTP_200_OK)

    client = TestClient(app)
    response = client.get("/route")

    assert response.status_code == Status.HTTP_200_OK
    assert response.json() == {"message": "ok"}
