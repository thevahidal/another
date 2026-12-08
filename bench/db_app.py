from another import Another, HTTPException, Response, db


app = Another()


@app.get("/users/{id}")
def get_user(req):
    user = db.one("SELECT id, name, email FROM users WHERE id = $1", req.params["id"])
    posts = db.all("SELECT id, title FROM posts WHERE user_id = $1 ORDER BY id", req.params["id"])
    if user is None:
        raise HTTPException(404, "User not found")
    return Response({"user": user, "posts": posts})
