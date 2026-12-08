CREATE TABLE authors (
    id int PRIMARY KEY,
    name text NOT NULL,
    bio text
);

CREATE TABLE posts (
    id int PRIMARY KEY,
    author_id int NOT NULL REFERENCES authors,
    title text NOT NULL,
    content text NOT NULL,
    published_on date
);

CREATE TABLE comments (
    id int PRIMARY KEY,
    post_id int NOT NULL REFERENCES posts,
    name text NOT NULL,
    content text NOT NULL
);

CREATE INDEX ON posts (author_id);
CREATE INDEX ON comments (post_id);

INSERT INTO authors VALUES
    (1, 'Ada', 'Writes about engines.'),
    (2, 'Linus', NULL);

INSERT INTO posts VALUES
    (1, 1, 'Hello, engine', 'The first post.', '2026-01-05'),
    (2, 1, 'Why 100% compiled?', 'Because it is fun.', '2026-02-10'),
    (3, 2, 'Reading from Postgres', 'One query at a time.', '2026-03-15'),
    (4, 2, 'Unfinished engine ideas', 'A draft.', NULL);

INSERT INTO comments VALUES
    (1, 1, 'Grace', 'Nice start!'),
    (2, 1, 'Alan', 'Does it halt?');
