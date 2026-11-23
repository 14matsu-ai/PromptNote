from .ast import Kind
from .parser import parse
from .profiles import ModelProfile, RuntimeProfile
from .semantic import simple_tag


def tag_suffix(text: str, offset: int, runtime: RuntimeProfile, *, comma: bool, space: bool) -> tuple[int, str] | None:
    """Return the delimiter at a completed top-level tag and the span it replaces."""
    if not (comma or space):
        return None
    for node in parse(text, runtime).children:
        if node.end_offset == offset and runtime.supports(node) and (tag := simple_tag((node,))) is not None:
            if tag.raw_text.replace(".", "", 1).isdecimal():
                return None
            break
    else:
        return None
    right = text[offset:]
    remaining = right.lstrip(" \t")
    padding = right[:len(right) - len(remaining)]
    if remaining.startswith((",", "，", "、")):
        after_comma = remaining[1:]
        tail = after_comma[:len(after_comma) - len(after_comma.lstrip(" \t"))]
        return offset + len(padding) + 1 + len(tail), padding + remaining[0] + (tail or (" " if space else ""))
    if not remaining or remaining[0] in "\r\n\u2028\u2029":
        return offset + len(padding), ("," if comma else "") + (padding or (" " if space else ""))
    return None


class SeparatorPolicy:
    def __init__(self, runtime: RuntimeProfile, model: ModelProfile):
        self.runtime = runtime
        self.separator = model.separator if model.separator is not None else runtime.separator

    def insert(self, text: str, start: int, end: int, fragment: str, *, raw=False) -> str:
        """Calculate the insertion text for a selection or a top-level tag boundary."""
        if raw or not fragment or start != end:
            return fragment
        document = parse(text, self.runtime)
        for node in document.children:
            if node.start_offset < start < node.end_offset and node.kind != Kind.SPACE:
                return fragment
            if node.end_offset == start and node.kind == Kind.COMMENT and node.raw_text.startswith(("//", "#")):
                return fragment
        left = text[:start]
        right = text[start:]
        before = self._separator(left, fragment)
        after = self._separator(fragment, right)
        return before + fragment + after

    def _separator(self, left: str, right: str) -> str:
        if not left.strip() or not right.strip() or left.endswith(("\n", "\r")) or right.startswith(("\n", "\r")):
            return ""
        if left.rstrip(" \t").endswith((",", "，", "、")):
            return "" if left[-1:].isspace() or right[:1].isspace() else " "
        if right.lstrip(" \t").startswith((",", "，", "、")):
            return ""
        if right[:1].isspace():
            return self.separator.rstrip(" \t")
        return self.separator
