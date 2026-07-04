from another import Another, Request, Response, Status
from another.testclient import TestClient


def test_two_apps_do_not_share_routes():
    app_one = Another()
    app_two = Another()

    @app_one.get("/only-on-one")
    def handler_one(req: Request):
        return Response({"app": "one"}, status=Status.HTTP_200_OK)

    @app_two.get("/only-on-two")
    def handler_two(req: Request):
        return Response({"app": "two"}, status=Status.HTTP_200_OK)

    client_one = TestClient(app_one)
    client_two = TestClient(app_two)

    assert client_one.get("/only-on-one").status_code == Status.HTTP_200_OK
    assert client_one.get("/only-on-two").status_code == Status.HTTP_404_NOT_FOUND

    assert client_two.get("/only-on-two").status_code == Status.HTTP_200_OK
    assert client_two.get("/only-on-one").status_code == Status.HTTP_404_NOT_FOUND
