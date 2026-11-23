import re
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True, slots=True)
class Token:
    kind: str
    start: int
    end: int


NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
URL = re.compile(r"(?:[A-Za-z][\w+.-]*://|www\.)[^\s<>{}\[\]|]+", re.IGNORECASE)
NETWORK = re.compile(r"<[^\s<>:]+:[^<>\r\n]*>")
ANGLE = re.compile(r"<[^<>\r\n]*>")
EMBEDDING = re.compile(r"embedding:([^,\s，、\[\]()<>{}|]+)")
PATH_CHAR = re.compile(r"[\w./*?+ -]")
PATH_VARIABLE = re.compile(r"\x24\{\s*[A-Za-z_-][A-Za-z0-9_-]*(?:\s*:[^{}\r\n]*)?\s*\}")
DECIMAL_GROUP = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w.])")
PUNCTUATION = set("()[]{}<>|:=,，、\\#/$%")
DOUBLE = {"${": "variable", "%{": "wrap", "::": "::", "$$": "$$", "?=": "?="}


def scan_wildcard(text: str, start: int) -> tuple[int, str, str, str | None] | None:
    """Read the path and optional balanced argument list as a single token."""
    cursor = start + 2
    sampler = text[cursor:cursor + 1]
    if sampler in ("~", "@", "!"):
        cursor += 1
    else:
        sampler = ""
    first = cursor
    while cursor < len(text) and not text.startswith("__", cursor):
        variable = PATH_VARIABLE.match(text, cursor) if text[cursor] == "$" else None
        if variable:
            cursor = variable.end()
        elif PATH_CHAR.fullmatch(text[cursor]):
            cursor += 1
        else:
            break
    name = text[first:cursor]
    if not name or name[0].isspace():
        return None
    if text.startswith("__", cursor) and not name[-1].isspace():
        return cursor + 2, sampler, name, None
    if text[cursor:cursor + 1] != "(":
        return None
    arg_start = cursor + 1
    depth = 1
    cursor = arg_start
    # A malformed candidate must not consume the rest of a large prompt on each "__".
    limit = min(len(text), arg_start + 4096)
    while cursor < limit:
        char = text[cursor]
        if char in "\r\n":
            return None
        if char == "\\":
            cursor += 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                if text.startswith("__", cursor + 1):
                    return cursor + 3, sampler, name.rstrip(), text[arg_start:cursor]
                return None
        cursor += 1
    return None


def lex(text: str) -> Iterator[Token]:
    index = 0
    line_has_text = False
    while index < len(text):
        start = index
        char = text[index]
        pair = text[index:index + 2]
        kind = "word"
        match = None
        if char.isspace():
            kind = "space"
            index += 1
            while index < len(text) and text[index].isspace():
                index += 1
            if any(c in text[start:index] for c in ("\r", "\n", "\u2028", "\u2029")):
                line_has_text = False
            yield Token(kind, start, index)
            continue
        if char == "\\":
            kind = "escape" if index + 1 < len(text) else "unknown"
            index += min(2, len(text) - index)
        elif pair in DOUBLE:
            kind = DOUBLE[pair]
            index += 2
        elif pair in ("//", "/*") or (
            char == "#" and (not line_has_text or not text[index + 1:index + 2] or text[index + 1].isspace())
        ):
            if pair == "/*":
                close = text.find("*/", index + 2)
                kind = "comfy-comment" if close >= 0 else "open-comment"
                index = close + 2 if close >= 0 else len(text)
            else:
                kind = "dp-comment" if char == "#" else "comfy-comment"
                index += 1
                while index < len(text) and text[index] not in "\r\n\u2028\u2029":
                    index += 1
        elif (char.isascii() and char.isalpha()) and (match := URL.match(text, index)):
            kind = "url"
            index = match.end()
            excess = match[0].count(")") - match[0].count("(")
            while excess > 0 and text[index - 1] == ")":
                index -= 1
                excess -= 1
        elif char == "<" and (match := ANGLE.match(text, index)):
            kind = "network" if NETWORK.fullmatch(match[0]) else "unknown"
            index = match.end()
        elif char == "<" and index + 1 < len(text) and text[index + 1].isalpha():
            kind = "open-network" if text.startswith(("<lora:", "<hypernet:"), index) else "unknown"
            index += 1
            while index < len(text) and text[index] not in "<>\r\n":
                index += 1
        elif char == "e" and (match := EMBEDDING.match(text, index)):
            kind = "embedding"
            index = match.end()
        elif pair == "__" and (wildcard := scan_wildcard(text, index)):
            kind = "wildcard"
            index = wildcard[0]
        elif char in "0123456789" and (match := DECIMAL_GROUP.match(text, index)):
            kind = "number"
            index = match.end()
        elif char in PUNCTUATION:
            kind = char
            index += 1
        else:
            index += 1
            while index < len(text) and not text[index].isspace() and text[index] not in PUNCTUATION:
                if text[index:index + 2] in ("__", "?="):
                    break
                index += 1
        line_has_text = True
        yield Token(kind, start, index)
