from another import Another, execute

app = Another()


@app.put("/tags/{id}")
def replace_tag(id: int, name: str) -> None:
    execute(t"insert into tags values ({id}, {name})")
    execute(t"delete from tags where id = {id} and name <> {name}")
