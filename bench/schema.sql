CREATE TABLE users (id int PRIMARY KEY, name text NOT NULL, email text NOT NULL);
CREATE TABLE posts (id serial PRIMARY KEY, user_id int NOT NULL REFERENCES users, title text NOT NULL);

INSERT INTO users SELECT n, 'User ' || n, 'user' || n || '@example.com' FROM generate_series(1, 10000) n;
INSERT INTO posts (user_id, title) SELECT u, 'Post ' || p || ' by user ' || u
FROM generate_series(1, 10000) u, generate_series(1, 10) p;

CREATE INDEX ON posts (user_id);
VACUUM ANALYZE;
