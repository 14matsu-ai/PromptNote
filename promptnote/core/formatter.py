from collections.abc import Mapping
from difflib import unified_diff
import re

from .ast import Kind, Node
from .lint import (COMMA_RULES, RULES, Edit, FragmentContext, apply_edits, comma_scopes, describe,
                   editable_tags, underscore_replacement)
from .parser import parse
from .profiles import ModelProfile, RuntimeProfile
from .semantic import TagInfo, fields, simple_tag, tag_key


def preview_diff(before: str, after: str, before_name="Before", after_name="After") -> str:
    if before == after:
        return "No changes."
    lines = unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                         fromfile=before_name, tofile=after_name)
    # Preserve the distinction between the diff's line endings and the prompt's.
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of prompt\n"
                   for line in lines)


def safe_fixes(text, findings, rule_id: str | None = None) -> str:
    edits = [d.fix for d in findings if d.fix and d.batch_safe and (rule_id is None or d.rule_id == rule_id)]
    return apply_edits(text, edits)


def normalize_commas(text: str, runtime: RuntimeProfile, context=FragmentContext.FULL_PROMPT,
                     *, selection: tuple[int, int] | None = None) -> str:
    """Fix separators using the whole prompt while confining edits to the selected span."""
    first, last = selection if selection is not None else (0, len(text))
    if not 0 <= first <= last <= len(text):
        raise ValueError("Invalid selection range.")
    selected = selection is not None
    overrides = {rule: "Style" if rule in COMMA_RULES else "Off" for rule in RULES}
    # A duplicate separator can conceal the final separator's spacing. Reparse after removing it.
    for rule_id in ("ANIMA-DOUBLE-COMMA", None):
        findings = describe(parse(text, runtime), runtime, overrides=overrides, context=context,
                            check_spacing=selected, check_choice_spacing=selected)
        if selected:
            findings = [
                finding for finding in findings if finding.fix
                and first <= finding.start <= finding.end <= last
                and first <= finding.fix.start <= finding.fix.end <= last
            ]
        updated = safe_fixes(text, findings, rule_id)
        last += len(updated) - len(text)
        text = updated
    if not selected or context == FragmentContext.DYNAMIC_TEMPLATE:
        return text
    edits = []
    for children in comma_scopes(parse(text, runtime), runtime, attention=True, choices=True):
        significant = (node for node in reversed(children) if node.kind != Kind.SPACE)
        separator = next(significant, None)
        if (separator is None or separator.kind != Kind.SEPARATOR or next(significant, None) is None
                or not first <= separator.start_offset < separator.end_offset <= last):
            continue
        start, end = separator.start_offset, separator.end_offset
        while end < last and text[end] in " \t\u3000":
            end += 1
        edits.append(Edit(start, end, "", text[start:end]))
    return apply_edits(text, edits)


def normalize_inline_whitespace(text: str, runtime: RuntimeProfile) -> str:
    edits = []
    for node in parse(text, runtime).children:
        if node.kind == Kind.TAG and re.search(r"[ \t]{2,}|\t", node.raw_text):
            replacement = re.sub(r"[ \t]+", " ", node.raw_text)
            edits.append(Edit(node.start_offset, node.end_offset, replacement, node.raw_text))
    return apply_edits(text, edits)


def normalize_underscores(document: Node, dictionary: Mapping[str, TagInfo], allowlist: tuple[str, ...] = ()) -> str:
    edits = []
    for tag in editable_tags(document):
        replacement = underscore_replacement(tag.raw_text, dictionary, allowlist)
        if replacement is not None:
            edits.append(Edit(tag.start_offset, tag.end_offset, replacement, tag.raw_text))
    return apply_edits(document.raw_text, edits)


def normalize_line_endings(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def format_dynamic_prompt(text: str, runtime: RuntimeProfile) -> str:
    """Normalize inline option delimiters for the Dynamic Prompts dialect."""
    if "variable" not in runtime.capabilities:
        return text
    edits = []
    for node in parse(text, runtime).walk():
        if node.kind not in (Kind.CHOICE, Kind.WEIGHTED_CHOICE, Kind.MULTI) or not runtime.supports(node):
            continue
        for i, mark in enumerate(node.children):
            if mark.kind != Kind.SYNTAX or mark.raw_text != "|":
                continue
            left, right = node.children[i - 1], node.children[i + 1]
            if not left.raw_text.strip() or not right.raw_text.strip():
                continue
            start, end = mark.start_offset, mark.end_offset
            while start > left.start_offset and text[start - 1] in " \t":
                start -= 1
            while end < right.end_offset and text[end] in " \t":
                end += 1
            if text[start - 1] in "\r\n" or text[end:end + 1] in ("\r", "\n"):
                continue
            edits.append(Edit(start, end, " | ", text[start:end]))
    return apply_edits(text, edits)


def sort_categories(text: str, runtime: RuntimeProfile, model: ModelProfile,
                    dictionary: Mapping[str, TagInfo]) -> str:
    document = parse(text, runtime)
    if not model.recommended_order or any(c in text for c in "\r\n\u2028\u2029"):
        return text
    sections = fields(document)
    entries = []
    for section in sections:
        tag = simple_tag(section)
        significant = [node for node in section if node.kind != Kind.SPACE]
        if tag is None or len(significant) != 1:
            return text
        entry = dictionary.get(tag_key(tag.raw_text))
        if entry is None or not entry.category:
            return text
        entries.append((entry.category, significant[0].raw_text))
    rank = {category: i for i, group in enumerate(model.recommended_order) for category in group}
    ordered = sorted(entries, key=lambda entry: rank.get(entry[0], rank.get("general", len(rank))))
    if ordered == entries:
        return text
    return (model.separator or runtime.separator).join(raw for _, raw in ordered)
