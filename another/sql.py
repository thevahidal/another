"""Finds the quotes and comments in SQL, where a parameter would not be read as a value."""

import re

OPENING = re.compile(r"--|/\*|(?<![\w$])[eE]'|'|\"|(?<![\w$])\$(?:[A-Za-z_]\w*)?\$|(?<![\w$])\$\d")
COMMENT = re.compile(r"/\*|\*/")
LEADING = re.compile(r"\s+|--[^\n]*|/\*")
WRITES = {"insert", "update", "delete", "merge", "truncate"}
# Each matches the rest of a quote or line comment, up to and including its end.
REST = {
    "--": r".*?\n",
    "'": r"[^']*'",
    "e'": r"(?:\\.|[^\\'])*'",
    '"': r'[^"]*"',
}


def skip_quoted(text: str, rest: str | None) -> str | None:
    """Reads SQL and returns what is left of the quote or comment that it ends in, or None."""
    position = 0
    while True:
        # Block comments nest, so their rest is "/*" once for each level.
        if rest is not None and rest.startswith("/*"):
            match = COMMENT.search(text, position)
            if match is None:
                return rest
            rest = rest + "/*" if match.group() == "/*" else rest[2:] or None
            position = match.end()
            continue
        if rest is not None:
            match = re.compile(rest, re.DOTALL).match(text, position)
            if match is None:
                return rest
            position, rest = match.end(), None

        match = OPENING.search(text, position)
        if match is None:
            return None
        token = match.group()
        if token[0] == "$" and token[1:].isdigit():
            raise ValueError("write `{value}` in the t-string instead of `$1`")
        rest = token if token == "/*" else REST.get(token.lower(), r".*?" + re.escape(token))
        position = match.end()


def writes(sql: str) -> bool:
    """Whether the SQL starts with a statement that changes rows."""
    position = 0
    while position is not None and (match := LEADING.match(sql, position)):
        position = end_of_comment(sql, match.end()) if match.group() == "/*" else match.end()
    word = position is not None and re.match(r"[A-Za-z]+", sql[position:])
    return bool(word) and word.group().lower() in WRITES


def end_of_comment(sql: str, position: int) -> int | None:
    depth = 1
    for match in COMMENT.finditer(sql, position):
        depth += 1 if match.group() == "/*" else -1
        if depth == 0:
            return match.end()
    return None
