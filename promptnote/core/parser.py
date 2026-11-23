from dataclasses import replace
import math
import re

from .ast import Kind, Node
from .lexer import EMBEDDING, NUMBER, Token, lex, scan_wildcard
from .profiles import RUNTIMES, RuntimeProfile


OPENERS = {"(": ")", "[": "]", "{": "}", "variable": "}", "wrap": "}"}
CLOSERS = frozenset(OPENERS.values())
TAG = re.compile(r"@?[\w][\w @.'’+\-\u3000\t]*", re.UNICODE)
IDENTIFIER = re.compile(r"[A-Za-z_-][A-Za-z0-9_-]*")
COUNT = re.compile(r"(?:[0-9]{1,6}|[0-9]{0,6}-[0-9]{0,6})")
PARAMETER = re.compile(r"\s*([A-Za-z_-][A-Za-z0-9_-]*)\s*=\s*(.+)")
LEAVES = {",": Kind.SEPARATOR, "，": Kind.SEPARATOR, "、": Kind.SEPARATOR,
          "space": Kind.SPACE, "escape": Kind.ESCAPE, "url": Kind.UNKNOWN,
          "number": Kind.TEXT, "unknown": Kind.UNKNOWN}


def parse(text: str, runtime: RuntimeProfile = RUNTIMES["a1111-dp"]) -> Node:
    """Recognize the supported syntax union while recording runtime-specific features."""
    return _Parser(text, runtime).parse()


def _number(text: str) -> float | None:
    text = text.strip()
    if re.fullmatch(NUMBER, text) is None:
        return None
    value = float(text)
    return value if math.isfinite(value) else None


def _parameters(text: str) -> tuple[tuple[str, str], ...] | None:
    starts = [0]
    depth = 0
    escaped = False
    for i, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            starts.append(i + 1)
    args = []
    for first, last in zip(starts, [*starts[1:], len(text) + 1]):
        argument = text[first:last - 1].strip()
        if not argument and first > 0 and last == len(text) + 1:
            continue
        match = PARAMETER.fullmatch(argument)
        if match is None or not match[2].strip():
            return None
        value = re.sub(r"\\([,=()])", r"\1", match[2]).strip()
        args.append((match[1], value))
    return tuple(args)


class _Parser:
    def __init__(self, text: str, runtime: RuntimeProfile):
        self.text = text
        self.runtime = runtime
        self.tokens = list(lex(text))
        self.index = 0

    def node(self, kind: Kind, start: int, end: int, children=(), **fields) -> Node:
        return Node(kind, start, end, self.text[start:end], tuple(children), **fields)

    def parse(self) -> Node:
        parts = self.sequence()
        return self.node(Kind.DOCUMENT, 0, len(self.text), self.tags(parts))

    def sequence(self, stop: frozenset[str] = frozenset(), depth: int = 0) -> list[Node]:
        parts = []
        while self.index < len(self.tokens):
            token = self.tokens[self.index]
            if token.kind in stop:
                break
            self.index += 1
            if token.kind in OPENERS:
                parts.append(self.group(token, depth))
            else:
                parts.append(self.atom(token))
        return parts

    def atom(self, token: Token) -> Node:
        kind, start, end = token.kind, token.start, token.end
        raw = self.text[start:end]
        fields = {}
        if kind in CLOSERS:
            result = Kind.UNKNOWN
            fields["issue"] = "Unmatched closing bracket."
        elif kind == "open-network":
            result = Kind.UNKNOWN
            fields["issue"] = "Unclosed network reference."
        elif kind in ("comfy-comment", "dp-comment", "open-comment"):
            result = Kind.COMMENT
            fields["feature"] = "dp_comment" if kind == "dp-comment" else "comfy_comment"
            if kind == "open-comment":
                fields["issue"] = "Unclosed block comment."
        elif kind == "wildcard":
            return self.wildcard(start, end, raw)
        elif kind == "network":
            return self.network(start, end, raw)
        elif kind == "embedding":
            result = Kind.EMBEDDING
            fields = {"feature": "embedding", "name": EMBEDDING.fullmatch(raw)[1], "dialect": "comfy"}
        elif kind == "word" and raw == "BREAK":
            result = Kind.BREAK
            fields["feature"] = "break"
        elif kind in (":", "::", "|", "$$", "=", "?="):
            result = Kind.SYNTAX
        else:
            result = LEAVES.get(kind, Kind.TEXT)
        return self.node(result, start, end, **fields)

    def wildcard(self, start: int, end: int, raw: str) -> Node:
        _, sampler, name, params = scan_wildcard(raw, 0)
        args = _parameters(params) if params is not None else ()
        if args is None:
            return self.node(Kind.UNKNOWN, start, end)
        glob = "*" in name or "?" in name
        kind = Kind.TEMPLATE if params is not None else Kind.GLOB if glob else Kind.WILDCARD
        feature = {Kind.TEMPLATE: "template", Kind.GLOB: "glob", Kind.WILDCARD: "wildcard"}[kind]
        return self.node(kind, start, end, name=name, feature=feature, dialect=sampler,
                         arguments=args)

    def network(self, start: int, end: int, raw: str) -> Node:
        prefix, *parts = raw[1:-1].split(":")
        name = parts[0]
        weight = _number(parts[1]) if len(parts) > 1 else None
        if prefix == "lora":
            named = {key: value for key, sep, value in (part.partition("=") for part in parts[1:]) if sep}
            positionals = [part for part in parts[1:] if "=" not in part]
            impact = bool({"LBW", "LOADER"} & named.keys()) or (
                self.runtime.id == "impact" and not ({"te", "unet", "dyn"} & named.keys())
            )
            dialect, feature = ("impact", "impact_lora") if impact else ("a1111", "a1111_lora")
            args = (("payload", ":".join(parts[1:])),)
            first_weight = parts[1] if weight is not None else "1.0"
            second_weight = parts[2] if len(parts) > 2 and _number(parts[2]) is not None else ""
            if impact:
                args += (("model_weight", first_weight), ("clip_weight", second_weight or first_weight))
            else:
                first_weight = named.get("te", first_weight)
                args += (("te_weight", first_weight), ("unet_weight", named.get("unet", second_weight or first_weight)))
            weight = _number(first_weight)
            issue = ""
            if not name.strip():
                issue = "LoRA reference needs a name."
            elif not impact and any(_number(value) is None for value in
                                    (*positionals[:2], *(named[key] for key in ("te", "unet") if key in named))):
                issue = "Invalid LoRA weight."
            return self.node(Kind.LORA, start, end, name=name, weight=weight, dialect=dialect,
                             feature=feature, arguments=args, issue=issue)
        kind = Kind.HYPERNET if prefix == "hypernet" else Kind.NETWORK
        return self.node(kind, start, end, name=name, weight=weight, dialect="a1111",
                         feature="extra_network", arguments=(("payload", ":".join(parts[1:])),))

    def group(self, token: Token, depth: int) -> Node:
        kind, start, first = token.kind, token.start, token.end
        closing = OPENERS[kind]
        if depth >= 64:
            stack = [closing]
            end = first
            while self.index < len(self.tokens) and stack:
                current = self.tokens[self.index]
                self.index += 1
                end = current.end
                if current.kind in OPENERS:
                    stack.append(OPENERS[current.kind])
                elif current.kind == stack[-1]:
                    stack.pop()
            return self.node(Kind.UNKNOWN, start, end, issue="Nesting limit exceeded.")
        content = self.sequence(CLOSERS, depth + 1)
        if self.index == len(self.tokens) or self.tokens[self.index].kind != closing:
            end = self.tokens[self.index - 1].end
            return self.node(Kind.UNKNOWN, start, end, issue="Unclosed prompt bracket.")
        last = self.tokens[self.index]
        self.index += 1
        end = last.end
        if kind in ("{", "variable", "wrap"):
            return self.dynamic(token, last, content)
        # An attached, argument-shaped call can belong to a custom node.
        if (kind == "(" and start and (self.text[start - 1].isalnum() or self.text[start - 1] == "_")
                and any(node.kind == Kind.SEPARATOR or node.raw_text in ("=", "?=") for node in content)):
            return self.node(Kind.UNKNOWN, start, end)
        left = self.node(Kind.SYNTAX, start, first)
        right = self.node(Kind.SYNTAX, last.start, end)
        colons = self.markers(content, {":", "::"})
        pipes = self.markers(content, {"|"})
        if kind == "[" and pipes:
            pieces = self.options(content, first, last.start, pipes)
            return self.node(Kind.ALTERNATING, start, end, [left, *pieces, right],
                             feature="alternating", dialect="a1111")
        if colons:
            marker = content[colons[-1]]
            weight = _number(self.text[marker.end_offset:last.start])
            if weight is not None:
                if kind == "[" and len(colons) <= 2:
                    pieces = self.options(content, first, last.start, colons)
                    if marker.raw_text == "::":
                        empty = self.node(Kind.OPTION, marker.start_offset + 1, marker.start_offset + 1)
                        pieces[-2:-1] = [self.node(Kind.SYNTAX, marker.start_offset, empty.start_offset),
                                         empty, self.node(Kind.SYNTAX, empty.start_offset, marker.end_offset)]
                    step = pieces[-1]
                    pieces[-1] = replace(step, kind=Kind.WEIGHT, weight=weight, children=())
                    return self.node(Kind.SCHEDULE, start, end, [left, *pieces, right], weight=weight,
                                     feature="schedule", dialect="a1111")
                if kind == "(" and len(colons) == 1 and marker.raw_text == ":":
                    number = self.node(Kind.WEIGHT, marker.end_offset, last.start, weight=weight)
                    children = [left, *self.tags(content[:colons[0]]), marker, number, right]
                    return self.node(Kind.WEIGHTED, start, end, children, weight=weight, feature="attention")
            suffix = self.text[marker.end_offset:last.start].strip()
            if kind == "(" and len(colons) == 1 and marker.raw_text == ":" and (
                not suffix or re.match(r"[+\-.\d]", suffix)
            ):
                return self.node(Kind.UNKNOWN, start, end, issue="Invalid attention weight.")
            return self.node(Kind.UNKNOWN, start, end)
        if pipes:
            return self.node(Kind.UNKNOWN, start, end)
        feature = "bracket_attention" if kind == "[" else "attention"
        return self.node(Kind.ATTENTION, start, end, [left, *self.tags(content), right],
                         weight=1 / 1.1 if kind == "[" else 1.1, feature=feature)

    @staticmethod
    def markers(parts: list[Node], marks: set[str]) -> list[int]:
        return [i for i, node in enumerate(parts) if node.kind == Kind.SYNTAX and node.raw_text in marks]

    def options(self, parts, first, last, markers, weighted=False):
        options = []
        lo = 0
        for index in [*markers, len(parts)]:
            marker = parts[index] if index < len(parts) else None
            end = marker.start_offset if marker else last
            section = parts[lo:index]
            weight = None
            if weighted:
                double_colon = self.markers(section, {"::"})
                if double_colon:
                    split = double_colon[0]
                    colon = section[split]
                    value = _number(self.text[first:colon.start_offset])
                    if value is not None and value >= 0:
                        weight = value
                        weight_node = self.node(Kind.WEIGHT, first, colon.start_offset, weight=weight)
                        section = [weight_node, colon, *section[split + 1:]]
            options.append(self.node(Kind.OPTION, first, end, self.tags(section), weight=weight))
            if marker:
                options.append(marker)
                first = marker.end_offset
                lo = index + 1
        return options

    def dynamic(self, token: Token, last: Token, parts: list[Node]) -> Node:
        first, stop = token.end, last.start
        start, end = token.start, last.end
        left, right = self.node(Kind.SYNTAX, start, first), self.node(Kind.SYNTAX, stop, end)
        if token.kind == "variable":
            marks = self.markers(parts, {"=", "?=", ":"})
            name_end = parts[marks[0]].start_offset if marks else stop
            name = self.text[first:name_end].strip()
            if not IDENTIFIER.fullmatch(name):
                return self.node(Kind.UNKNOWN, start, end)
            operator = parts[marks[0]].raw_text if marks else ""
            kind = Kind.ASSIGN if operator in ("=", "?=") else Kind.VARIABLE
            children = [left, self.node(Kind.SYNTAX, first, name_end)]
            immediate = False
            if marks:
                marker = parts[marks[0]]
                value_start = marker.end_offset
                suffix = parts[marks[0] + 1:]
                trimmed = self.text[value_start:stop].lstrip()
                immediate = kind == Kind.ASSIGN and trimmed.startswith("!")
                if immediate:
                    value_start = stop - len(trimmed) + 1
                    suffix = self.after(suffix, value_start)
                children.extend([self.node(Kind.SYNTAX, name_end, value_start),
                                 self.node(Kind.OPTION, value_start, stop, self.tags(suffix))])
            return self.node(kind, start, end, [*children, right], name=name, feature="variable",
                             dialect="dynamicprompts",
                             arguments=(("operator", operator), ("immediate", str(immediate))))
        dollar = self.markers(parts, {"$$"})
        if token.kind == "wrap":
            if len(dollar) == 1:
                return self.node(Kind.WRAP, start, end,
                                 [left, *self.options(parts, first, stop, dollar), right],
                                 feature="wrap", dialect="dynamicprompts")
            return self.node(Kind.UNKNOWN, start, end)
        sampler = ""
        stripped = self.text[first:stop].lstrip()
        if stripped[:1] in ("@", "~", "!") and self.runtime.id not in ("comfy", "impact"):
            sampler = stripped[0]
            first = stop - len(stripped) + 1
            parts = self.after(parts, first)
        args = []
        feature = "choice"
        dollar = self.markers(parts, {"$$"})
        if dollar:
            count = self.text[first:parts[dollar[0]].start_offset].strip()
            if COUNT.fullmatch(count):
                count_min, _, count_max = count.partition("-")
                if "-" not in count:
                    count_max = count_min
                separator = ", "
                cut = dollar[0]
                if len(dollar) >= 2:
                    separator = self.text[parts[cut].end_offset:parts[dollar[1]].start_offset]
                    cut = dollar[1]
                first = parts[cut].end_offset
                parts = parts[cut + 1:]
                args.extend((("min", count_min or "1"), ("max", count_max), ("separator", separator)))
                feature = "multi_choice"
            else:
                return self.node(Kind.UNKNOWN, start, end)
        pipes = self.markers(parts, {"|"})
        if not pipes and not args and not sampler and "choice" not in self.runtime.capabilities:
            if not self.markers(parts, {"::"}):
                return self.node(Kind.UNKNOWN, start, end)
        if not pipes and not args and any(p.raw_text in ("=", "?=", ":") for p in parts):
            return self.node(Kind.UNKNOWN, start, end)
        options = self.options(parts, first, stop, pipes, weighted=True)
        if feature == "choice" and any(option.weight is not None for option in options):
            feature = "weighted_choice"
        kind = {"choice": Kind.CHOICE, "weighted_choice": Kind.WEIGHTED_CHOICE,
                "multi_choice": Kind.MULTI}[feature]
        left = self.node(Kind.SYNTAX, start, first)
        return self.node(kind, start, end, [left, *options, right], feature=feature,
                         dialect=sampler, arguments=tuple(args))

    def after(self, parts: list[Node], offset: int) -> list[Node]:
        return [self.node(node.kind, offset, node.end_offset) if node.start_offset < offset else node
                for node in parts if node.end_offset > offset]

    def tags(self, parts: list[Node]) -> list[Node]:
        result = []
        index = 0
        while index < len(parts):
            node = parts[index]
            if node.kind != Kind.TEXT:
                result.append(node)
                index += 1
                continue
            start = node.start_offset
            end = node.end_offset
            index += 1
            while index < len(parts):
                next_node = parts[index]
                if next_node.kind == Kind.TEXT:
                    end = next_node.end_offset
                    index += 1
                elif (next_node.kind == Kind.SPACE and index + 1 < len(parts)
                      and parts[index + 1].kind == Kind.TEXT
                      and all(char in " \t\u3000" for char in next_node.raw_text)):
                    end = parts[index + 1].end_offset
                    index += 2
                else:
                    break
            raw = self.text[start:end]
            kind = Kind.TAG if TAG.fullmatch(raw) else Kind.TEXT
            result.append(self.node(kind, start, end, name=raw if kind == Kind.TAG else ""))
        return result
