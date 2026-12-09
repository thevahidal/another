"""Finds the quotes and comments in SQL, where a parameter would not be read as a value."""

import re

OPENING = re.compile(r"--|/\*|(?<![\w$])[eE]'|'|\"|(?<![\w$])\$(?:[A-Za-z_]\w*)?\$|(?<![\w$])\$\d")
COMMENT = re.compile(r"/\*|\*/")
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
