from dataclasses import dataclass
from enum import StrEnum
from typing import Iterator


class Kind(StrEnum):
    DOCUMENT = "PromptDocument"
    TEXT = "PlainText"
    TAG = "Tag"
    SEPARATOR = "Separator"
    SPACE = "Whitespace"
    COMMENT = "Comment"
    SYNTAX = "Syntax"
    WEIGHT = "Weight"
    ATTENTION = "Attention"
    WEIGHTED = "WeightedAttention"
    SCHEDULE = "PromptSchedule"
    ALTERNATING = "AlternatingPrompt"
    CHOICE = "DynamicChoice"
    WEIGHTED_CHOICE = "WeightedChoice"
    MULTI = "MultiChoice"
    OPTION = "Option"
    WILDCARD = "WildcardReference"
    GLOB = "WildcardGlob"
    ASSIGN = "VariableAssignment"
    VARIABLE = "VariableReference"
    TEMPLATE = "TemplateCall"
    WRAP = "WrapExpression"
    NETWORK = "NetworkReference"
    LORA = "LoRAReference"
    EMBEDDING = "EmbeddingReference"
    HYPERNET = "HypernetworkReference"
    BREAK = "BreakNode"
    ESCAPE = "EscapedCharacter"
    UNKNOWN = "UnknownNode"


@dataclass(frozen=True, slots=True)
class Node:
    kind: Kind
    start_offset: int
    end_offset: int
    raw_text: str
    children: tuple["Node", ...] = ()
    name: str = ""
    weight: float | None = None
    dialect: str = ""
    feature: str = ""
    issue: str = ""
    arguments: tuple[tuple[str, str], ...] = ()

    def walk(self) -> Iterator["Node"]:
        yield self
        for child in self.children:
            yield from child.walk()


def serialize(node: Node) -> str:
    """Leaf spans partition each parent, including every delimiter and escape."""
    return "".join(map(serialize, node.children)) if node.children else node.raw_text
