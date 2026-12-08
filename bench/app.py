from another import Another, Request, Response, Status


app = Another()


@app.get("/hello")
def hello(req: Request):
    return Response({"message": "hello world"})


@app.get("/users/{id}")
def get_user(req: Request):
    return Response({"name": "Ada"}, status=Status.HTTP_200_OK)
