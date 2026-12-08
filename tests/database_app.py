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
