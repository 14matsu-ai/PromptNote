from collections.abc import Iterator
import re

from .semantic import SEMANTIC_COLORS, TagInfo


NAMED_COLORS = {
    "red": "#ff858c", "orange": "#ffad70", "yellow": "#f6d76d",
    "green": "#83d99a", "lime": "#b0e486", "olive": "#b9c97e",
    "teal": "#70d5c7", "cyan": "#7adff3", "aqua": "#7adff3",
    "blue": "#7db1ff", "navy": "#8aa9ef", "indigo": "#a7a8f7",
    "purple": "#c39cff", "violet": "#c39cff", "lavender": "#dec5ff",
    "pink": "#ffa9cf", "magenta": "#ee9de8", "crimson": "#ff858c",
    "brown": "#dbac8c", "beige": "#ead0ab", "gold": "#f2cf77",
    "silver": "#c4d2e3", "gray": "#aeb8c4", "grey": "#aeb8c4",
    "white": "#f7f9fc", "black": "#9eaabd",
}
BODY_PART_COLOR = "#eabca4"
BODY_PARTS = frozenset("""
    ankle ankles arm arms back belly biceps calf calves cheek cheeks chest chin collarbone
    collarbones ear ears elbow elbows eye eyes eyebrow eyebrows eyelash eyelashes face finger
    fingers fingernails foot feet forehead hand hands head heel heels hip hips jaw knee knees leg
    legs lip lips mouth neck nose palm palms shoulder shoulders shin shins skin stomach thigh thighs
    thumb thumbs toe toes torso waist wrist wrists
""".split())
PROPER_CATEGORIES = {"artist", "character", "series-copyright"}
WORDS = re.compile(r"[^\W_]+")
WORD_GAP = re.compile(r"[ \t_]+")
NON_NOUN_WORDS = frozenset("""
    a about above across after against along an and around as at before behind below beneath beside
    between beyond but by down during for from in inside into like near nor of off on onto or out
    outside over past per since than the through to toward under underneath up upon via while with
    within without this that these those some its their his her
    big bright closed dark deep glowing large light long open pale short shiny small vivid wide
    looking walking running standing sitting holding wearing smiling
""".split())


def tag_color_spans(raw: str, info: TagInfo | None, *, categories: bool, body_parts: bool,
                    named_colors: str) -> Iterator[tuple[int, int, str]]:
    """Yield disjoint color spans relative to a tag's source text."""
    category = info.category if info else ""
    base = (info.color or SEMANTIC_COLORS.get(category, "")) if categories and info else ""
    if category in PROPER_CATEGORIES or (not body_parts and named_colors == "off"):
        if base:
            yield 0, len(raw), base
        return

    words = list(WORDS.finditer(raw))
    index = 0
    position = 0
    while index < len(words):
        word = words[index]
        text = word[0].casefold()
        start, end = word.span()
        color = NAMED_COLORS.get(text) if named_colors in ("word", "noun") else None
        if color and named_colors == "noun" and index + 1 < len(words):
            following = words[index + 1]
            target = following[0].casefold()
            # Tags usually put the noun immediately after its color adjective.
            if (target.isalpha() and target not in NON_NOUN_WORDS and target not in NAMED_COLORS
                    and WORD_GAP.fullmatch(raw[end:following.start()])):
                end = following.end()
                index += 1
        if not color and body_parts and text in BODY_PARTS:
            color = BODY_PART_COLOR
        if color:
            if base and position < start:
                yield position, start, base
            yield start, end, color
            position = end
        index += 1
    if base and position < len(raw):
        yield position, len(raw), base
