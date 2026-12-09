"""The same rows for every contender, from a fixed seed."""

import random

POSTS = 2000
COMMENTS_PER_POST = 5
TAGS = ["python", "rust", "web", "databases", "testing", "design", "ops", "career"]


def posts():
    rng = random.Random(1)
    for number in range(1, POSTS + 1):
        yield (number, f"Author {rng.randrange(50)}", f"Post {number} about {rng.choice(TAGS)}", TAGS[number % len(TAGS)],
               " ".join(rng.choice(["alpha", "beta", "gamma", "delta", "engine", "query", "cache", "index"]) for _ in range(40)))


def comments():
    rng = random.Random(2)
    number = 0
    for post in range(1, POSTS + 1):
        for _ in range(COMMENTS_PER_POST):
            number += 1
            yield (number, post, f"Reader {rng.randrange(200)}", " ".join(rng.choice(["nice", "thanks", "agree", "wrong", "more", "please"]) for _ in range(12)))
