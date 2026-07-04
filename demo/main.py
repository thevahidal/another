import logging

from another import Another, HTTPException, Request, Response, Status


app = Another()
logger = logging.getLogger(__name__)


@app.use()
def log_request_middleware(req: Request):
	logger.info("%s %s", req.method, req.path)
	return req


@app.get("/route")
def get_route(req: Request):
	return Response({"message": "hello world"}, status=Status.HTTP_200_OK)


@app.post("/route")
def post_route(req: Request):
	return Response({**req.body, **req.query}, status=Status.HTTP_200_OK)


@app.get("/hello")
def hellow_another(req: Request):
	return Response({
        "message": "Hello!",
        "extra": req.query
    }, status=Status.HTTP_200_OK)


@app.get("/users/{id}")
def get_user(req: Request):
	if req.params["id"] == "0":
		raise HTTPException(Status.HTTP_404_NOT_FOUND, "User not found")

	return Response({"id": req.params["id"]}, status=Status.HTTP_200_OK)
