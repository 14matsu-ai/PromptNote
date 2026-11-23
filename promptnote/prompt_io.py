import re

from .library import Prompt


MARKDOWN_FIELD = re.compile(
    r"^##[ \t]+(?P<field>Positive|Negative)[ \t]*\r?\n(?:[ \t]*\r?\n)*"
    r"(?P<fence>~{3,}|\x60{3,})[^\r\n]*\r?\n"
    r"(?P<body>.*?)\n(?P=fence)[ \t]*\r?$",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)


def export_markdown(prompt: Prompt) -> str:
    longest = max(
        (len(run) for field in (prompt.positive, prompt.negative) for run in re.findall(r"~+", field)),
        default=2,
    )
    fence = "~" * max(3, longest + 1)
    return (
        f"# {prompt.title}\n\n"
        f"## Positive\n\n{fence}\n{prompt.positive}\n{fence}\n\n"
        f"## Negative\n\n{fence}\n{prompt.negative}\n{fence}\n"
    )


def import_markdown(text: str) -> dict[str, str]:
    """Read the two fenced fields emitted by PromptNote and compatible Markdown."""
    fields = {match["field"].casefold(): match["body"] for match in MARKDOWN_FIELD.finditer(text)}
    if not fields:
        return {"positive": text}
    heading = re.search(r"^#[ \t]+([^\r\n]+)", text, re.MULTILINE)
    if heading:
        fields["title"] = heading[1]
    return fields
