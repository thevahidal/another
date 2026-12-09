from another import Another, HTTPException, Response, db

app = Another()


@app.get("/users/{id}")
def get_user(req):
    user = db.one("SELECT id, name, active FROM users WHERE id = $1", req.params["id"])
    others = db.all("SELECT id FROM users WHERE id <> $1 ORDER BY id", req.params["id"])
    if user is None:
        raise HTTPException(404, "User not found")
    return Response({"user": user, "others": others})


@app.get("/one/{id}")
def one(req):
    user = db.one("SELECT id FROM users WHERE id = $1", req.params["id"])
    return Response(user)


@app.get("/all/{id}")
def all_users(req):
    users = db.all("SELECT id FROM users WHERE id = $1", req.params["id"])
    return Response(users)


@app.get("/branches/{id}")
def branches(req):
    """Docstrings may come before queries."""
    user = db.one("SELECT id FROM users WHERE id = $1", req.params["id"])
    first = db.one("SELECT id FROM users WHERE id = $1", "1")
    if user is not None:
        if req.params["id"] == "1":
            return Response([user, {"again": user}, req.params["id"]])
    else:
        if first is None:
            raise HTTPException(500)
        return Response({"missing": user, "first": first})
    return Response({"user": user}, status=201)
