from dataclasses import dataclass
import re

from .ast import Kind, Node


CATEGORIES = (
    "Subject Count", "Character", "Series / Copyright", "Species / Type", "Hair", "Eyes",
    "Face", "Body", "Appearance", "Clothing", "Footwear", "Headwear", "Accessories",
    "Expression", "Gaze", "Pose", "Gesture", "Action", "Interaction", "Situation", "Location",
    "Background", "Environment", "Interior", "Exterior", "Time", "Weather", "Camera Angle",
    "Camera Position", "Shot Size", "Perspective", "Lens", "Framing", "Composition",
    "Focus / Depth of Field", "Lighting", "Color / Palette", "Style", "Medium", "Artist",
    "Aesthetic", "Quality", "Score", "Meta", "Safety", "Positive", "Negative", "LoRA",
    "LyCORIS", "Embedding", "Checkpoint", "VAE", "Wildcard", "Technical", "User Defined",
    "Year", "General",
)
ASSET_TYPES = (
    "Tag", "Snippet", "Character", "Situation", "Style", "Artist", "Expression", "Pose",
    "Camera", "Background", "Quality Preset", "Negative Preset", "LoRA", "Embedding",
    "Wildcard", "Template", "Custom",
)
ASSET_CATEGORY = {"Quality Preset": "quality", "Negative Preset": "negative", "Camera": "camera-angle"}
SEMANTIC_COLORS = {
    "character": "#f4ab86", "expression": "#8bd8b1", "pose": "#c0abf5",
    "background": "#82c7e9", "artist": "#e6a9d2", "quality": "#e8c780",
    "camera-angle": "#a6c2f5", "situation": "#a7d5a3",
    "subject-count": "#8ed7d2", "series-copyright": "#a8b9ef", "species-type": "#b7d891",
    "hair": "#e3b3a6", "eyes": "#98c7eb", "face": "#e7a8b3", "body": "#d0b2eb",
    "appearance": "#d7b8e8", "clothing": "#b6b9ef", "footwear": "#b6b9ef",
    "headwear": "#b6b9ef", "accessories": "#c5a6ef", "gaze": "#8ed3ca",
    "gesture": "#b5a4ed", "action": "#b5a4ed", "location": "#9bcbb8",
    "environment": "#9bcbb8", "lighting": "#eed394", "color-palette": "#e7b4a0",
    "style": "#dbafd9", "medium": "#dbafd9", "score": "#e8c780",
    "meta": "#aebbd2", "safety": "#9fc8a3", "general": "#c4d1df",
}
SEED_TAGS = (
    ("smile", "expression", "笑顔", ""), ("angry", "expression", "怒り", ""),
    ("sad", "expression", "悲しい", ""), ("looking up", "gaze", "上目遣い", "looking_up"),
    ("standing", "pose", "立ち姿", ""), ("sitting", "pose", "座る", ""),
    ("blue eyes", "eyes", "青い目", "blue_eyes"), ("long hair", "hair", "長い髪", "long_hair"),
    ("city", "background", "街", ""), ("simple background", "background", "シンプルな背景", "simple_background"),
    ("masterpiece", "quality", "傑作", ""), ("best quality", "quality", "最高品質", ""),
    ("worst quality", "quality", "最低品質", ""), ("low quality", "quality", "低品質", ""),
    ("1girl", "subject-count", "女性一人", ""), ("1boy", "subject-count", "男性一人", ""),
    ("safe", "safety", "全年齢", ""), ("highres", "meta", "高解像度", ""),
)


def category_id(label: str) -> str:
    return re.sub(r"[\s/]+", "-", label.casefold())


def tag_key(name: str) -> str:
    return " ".join(name.lstrip("@").casefold().split())


@dataclass(frozen=True, slots=True)
class TagInfo:
    canonical_name: str
    category: str = ""
    category_label: str = ""
    translation: str = ""
    aliases: tuple[str, ...] = ()
    usage: int = 0
    source: str = ""
    notes: str = ""
    color: str = ""


def simple_tag(parts: list[Node] | tuple[Node, ...]) -> Node | None:
    significant = [p for p in parts if p.kind not in (Kind.SPACE, Kind.SYNTAX, Kind.WEIGHT)]
    if len(significant) != 1:
        return None
    item = significant[0]
    while item.kind in (Kind.ATTENTION, Kind.WEIGHTED):
        children = [p for p in item.children if p.kind not in (Kind.SPACE, Kind.SYNTAX, Kind.WEIGHT)]
        if len(children) != 1:
            return None
        item = children[0]
    return item if item.kind == Kind.TAG else None


def fields(document: Node) -> list[list[Node]]:
    """Split only at top-level separators and line boundaries."""
    result: list[list[Node]] = [[]]
    for node in document.children:
        if node.kind == Kind.SEPARATOR or (
            node.kind == Kind.SPACE and any(c in node.raw_text for c in "\r\n\u2028\u2029")
        ):
            result.append([])
        else:
            result[-1].append(node)
    return result
