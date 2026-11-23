from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
import re

from .ast import Kind, Node
from .profiles import MODELS, RUNTIMES, ModelProfile, RuntimeProfile
from .semantic import TagInfo, fields, simple_tag, tag_key


class Severity(StrEnum):
    ERROR = "Error"
    WARNING = "Warning"
    STYLE = "Style"
    INFO = "Info"


class FragmentContext(StrEnum):
    FULL_PROMPT = "FULL_PROMPT"
    PROMPT_FRAGMENT = "PROMPT_FRAGMENT"
    TAG = "TAG"
    DYNAMIC_TEMPLATE = "DYNAMIC_TEMPLATE"


@dataclass(frozen=True, slots=True)
class Edit:
    start: int
    end: int
    replacement: str
    expected: str


@dataclass(frozen=True, slots=True)
class Diagnostic:
    rule_id: str
    severity: Severity
    message: str
    start: int
    end: int
    fix: Edit | None = None
    batch_safe: bool = False


@dataclass(frozen=True, slots=True)
class Rule:
    title: str
    severity: Severity
    model_only: bool = False


RULES = {
    "PN001": Rule("Unmatched, incomplete or invalid syntax", Severity.ERROR),
    "PN002": Rule("Duplicate tag in the same scope", Severity.INFO),
    "COMFY001": Rule("Runtime capability", Severity.WARNING),
    "ANIMA-COMMA-SPACE": Rule("Use one ASCII space after a comma", Severity.STYLE, True),
    "ANIMA-COMMA-MULTISPACE": Rule("Use a single ASCII space after a comma", Severity.STYLE, True),
    "ANIMA-COMMA-PRESPACE": Rule("Remove whitespace before a tag separator", Severity.STYLE, True),
    "ANIMA-FULLWIDTH-COMMA": Rule("Use an ASCII comma between tags", Severity.STYLE, True),
    "ANIMA-FULLWIDTH-SPACE": Rule("Use ASCII spaces in tags", Severity.STYLE, True),
    "ANIMA-DOUBLE-COMMA": Rule("Empty tag between consecutive separators", Severity.WARNING, True),
    "ANIMA-UNDERSCORE": Rule("Consider using spaces instead of underscores in Anima tags", Severity.WARNING, True),
    "ANIMA-ARTIST-PREFIX": Rule("Anima artist tags use the @ prefix", Severity.WARNING, True),
    "ANIMA-TAG-ORDER": Rule("Consider grouping tags in the Anima order", Severity.INFO, True),
    "ANIMA-AESTHETIC-SCORE": Rule("Anima Aesthetic recommends omitting score tags", Severity.INFO, True),
}
COMMA_RULES = frozenset(rule for rule in RULES if "COMMA" in rule)
SCORES = frozenset(f"score_{i}" for i in range(1, 10))
UNDERSCORE_TAG = re.compile(r"@?[^\W_]+(?:[ -][^\W_]+)*(?:_[^\W_]+(?:[ -][^\W_]+)*)+")
FACE_TAG = re.compile(r"[a-z0-9]_[a-z0-9]", re.IGNORECASE)
OPAQUE = {Kind.UNKNOWN, Kind.TEXT, Kind.ESCAPE, Kind.SYNTAX, Kind.COMMENT}
TAG_LIST_CHOICES = {Kind.CHOICE, Kind.WEIGHTED_CHOICE, Kind.MULTI, Kind.ALTERNATING}


def underscore_candidate(raw: str, allowlist: tuple[str, ...] = ()) -> bool:
    if "_" not in raw or not UNDERSCORE_TAG.fullmatch(raw):
        return False
    key = tag_key(raw)
    return (key not in SCORES and not FACE_TAG.fullmatch(key)
            and key not in {tag_key(tag) for tag in allowlist})


def underscore_replacement(
    raw: str,
    dictionary: Mapping[str, TagInfo],
    allowlist: tuple[str, ...] = (),
    *,
    require_dictionary: bool = True,
) -> str | None:
    if not underscore_candidate(raw, allowlist):
        return None
    replacement = raw.replace("_", " ")
    if require_dictionary or " " in raw:
        if tag_key(raw) not in dictionary and tag_key(replacement) not in dictionary:
            return None
    return replacement


def toggle_tag_underscores(raw: str, dictionary: Mapping[str, TagInfo], allowlist: tuple[str, ...],
                           *, add_underscores: bool) -> str | None:
    if "_" in raw:
        return underscore_replacement(raw, dictionary, allowlist, require_dictionary=False)
    if add_underscores and " " in raw and not any(char.isspace() and char != " " for char in raw):
        candidate = raw.replace(" ", "_")
        if underscore_candidate(candidate, allowlist) and tag_key(raw) not in {tag_key(tag) for tag in allowlist}:
            return candidate
    return None


def editable_tags(node: Node):
    """Yield tag spans outside variable and template control expressions."""
    if node.kind == Kind.TAG:
        yield node
    elif node.kind not in (Kind.ASSIGN, Kind.VARIABLE, Kind.TEMPLATE, Kind.WRAP):
        for child in node.children:
            yield from editable_tags(child)


def apply_edits(text: str, edits: list[Edit] | tuple[Edit, ...]) -> str:
    """Apply edits to a single source version, rejecting stale or overlapping spans."""
    parts = []
    end = 0
    for edit in sorted(set(edits), key=lambda item: (item.start, item.end)):
        if not end <= edit.start <= edit.end <= len(text) or text[edit.start:edit.end] != edit.expected:
            raise ValueError("A fix no longer matches the prompt.")
        parts.extend((text[end:edit.start], edit.replacement))
        end = edit.end
    return "".join([*parts, text[end:]])


def describe(
    document: Node,
    runtime: RuntimeProfile = RUNTIMES["a1111-dp"],
    model: ModelProfile = MODELS["anima-base"],
    dictionary: Mapping[str, TagInfo] | None = None,
    overrides: Mapping[str, str] | None = None,
    underscore_allowlist: tuple[str, ...] = (),
    context: FragmentContext = FragmentContext.FULL_PROMPT,
    *,
    check_spacing: bool = False,
    check_choice_spacing: bool = False,
) -> list[Diagnostic]:
    source = document.raw_text
    dictionary = dictionary or {}
    levels = overrides or {}
    findings: list[Diagnostic] = []

    def report(rule_id, start, end, *, message="", edit=None, safe=False):
        rule = RULES[rule_id]
        override = levels.get(rule_id, "")
        enabled = rule_id in model.lint_rules or (
            check_spacing and (rule_id in COMMA_RULES or rule_id == "ANIMA-FULLWIDTH-SPACE")
        )
        if override == "Off" or (rule.model_only and not enabled and not override):
            return
        severity = Severity(override) if override else rule.severity
        fix = Edit(*edit, source[edit[0]:edit[1]]) if edit is not None else None
        findings.append(Diagnostic(rule_id, severity, message or rule.title, start, end, fix, safe))

    def syntax(node: Node, inactive=False):
        unsupported = not runtime.supports(node)
        if node.issue:
            report("PN001", node.start_offset, node.end_offset, message=node.issue)
        if unsupported and not inactive:
            report("COMFY001", node.start_offset, node.end_offset,
                   message=f"{node.kind.value} may be inactive in {runtime.name}.")
        for child in node.children:
            syntax(child, inactive or unsupported)

    syntax(document)
    if context == FragmentContext.DYNAMIC_TEMPLATE:
        return findings
    for children in comma_scopes(document, runtime, attention=check_spacing, choices=check_choice_spacing):
        _commas(source, children, report)
    seen = set()
    last_rank = -1
    ordering_reported = False
    ranks = {category: rank for rank, group in enumerate(model.recommended_order) for category in group}
    for parts in fields(document):
        significant = [part for part in parts if part.kind != Kind.SPACE]
        if len(significant) != 1:
            continue
        tag = simple_tag(significant)
        if tag is None:
            continue
        raw = tag.raw_text
        start, end = tag.start_offset, tag.end_offset
        key = tag_key(raw)
        entry = dictionary.get(key)
        category = entry.category if entry else _anima_special_category(key)
        # Treat weighted and unweighted forms as distinct. Nested choices are outside this scope.
        signature = (tuple(node.raw_text for node in significant) if significant[0] != tag else key)
        if signature in seen:
            report("PN002", start, end)
        seen.add(signature)
        if "\u3000" in raw:
            report("ANIMA-FULLWIDTH-SPACE", start, end,
                   edit=(start, end, raw.replace("\u3000", " ")), safe=True)
        if underscore_candidate(raw, underscore_allowlist):
            replacement = underscore_replacement(raw, dictionary, underscore_allowlist)
            edit = (start, end, replacement) if replacement is not None else None
            report("ANIMA-UNDERSCORE", start, end, edit=edit)
        if key in SCORES:
            report("ANIMA-AESTHETIC-SCORE", start, end)
        if entry and category == "artist" and not raw.startswith("@"):
            report("ANIMA-ARTIST-PREFIX", start, end, edit=(start, start, "@"))
        if context == FragmentContext.FULL_PROMPT and category and ranks:
            rank = ranks.get(category, ranks.get("general", len(ranks)))
            if rank < last_rank and not ordering_reported:
                report("ANIMA-TAG-ORDER", start, end)
                ordering_reported = True
            last_rank = max(last_rank, rank)
    return sorted(findings, key=lambda d: (d.start, d.end, d.rule_id))


def _anima_special_category(key: str) -> str:
    if key in SCORES:
        return "score"
    if re.fullmatch(r"year \d{4}", key) or key in {"newest", "recent", "mid", "early", "old"}:
        return "year"
    if re.fullmatch(r"\d+(?:girls?|boys?|others?)", key):
        return "subject-count"
    return ""


def comma_scopes(node: Node, runtime: RuntimeProfile, *, attention: bool, choices: bool):
    if node.kind == Kind.DOCUMENT:
        children = node.children
    elif attention and node.kind in (Kind.ATTENTION, Kind.WEIGHTED) and runtime.supports(node):
        children = node.children[1:-3] if node.kind == Kind.WEIGHTED else node.children[1:-1]
    elif choices and node.kind in TAG_LIST_CHOICES and runtime.supports(node):
        for child in node.children:
            if child.kind == Kind.OPTION:
                yield from comma_scopes(child, runtime, attention=attention, choices=choices)
        return
    elif choices and node.kind == Kind.OPTION:
        children = node.children[2:] if node.weight is not None else node.children
    else:
        return
    yield children
    for child in children:
        yield from comma_scopes(child, runtime, attention=attention, choices=choices)


def _commas(source: str, children: tuple[Node, ...], report) -> None:
    def boundary(node):
        return node.kind == Kind.SEPARATOR or (
            node.kind == Kind.SPACE and any(c in node.raw_text for c in "\r\n\u2028\u2029")
        )

    def field_is_safe(parts):
        return all(node.kind not in OPAQUE for node in parts)

    left = 0
    for i, node in enumerate(children):
        if not boundary(node):
            continue
        left_field = children[left:i]
        previous = children[left - 1] if left else None
        left = i + 1
        if node.kind != Kind.SEPARATOR:
            continue
        start, end = node.start_offset, node.end_offset
        has_left = any(part.kind != Kind.SPACE for part in left_field)
        if not has_left and previous is not None and previous.kind == Kind.SEPARATOR:
            report("ANIMA-DOUBLE-COMMA", start, end, edit=(previous.end_offset, end, ""), safe=True)
            continue
        j = i + 1
        while j < len(children) and not boundary(children[j]):
            j += 1
        right_field = children[i + 1:j]
        if not field_is_safe(left_field) or not field_is_safe(right_field):
            continue
        has_right = any(part.kind != Kind.SPACE for part in right_field)
        if not has_left and not has_right:
            continue
        pre = start
        while pre > 0 and source[pre - 1] in " \t\u3000":
            pre -= 1
        post = end
        while post < len(source) and source[post] in " \t\u3000":
            post += 1
        if node.raw_text != ",":
            report("ANIMA-FULLWIDTH-COMMA", start, end,
                   edit=(pre if has_left else start, post if has_right else end,
                         ", " if has_right else ","), safe=True)
        else:
            if pre < start and has_left:
                report("ANIMA-COMMA-PRESPACE", pre, end, edit=(pre, start, ""), safe=True)
            if has_right and source[end:post] != " ":
                rule = "ANIMA-COMMA-SPACE" if post == end else "ANIMA-COMMA-MULTISPACE"
                report(rule, start, max(end, post), edit=(end, post, " "), safe=True)
