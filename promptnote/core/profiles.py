import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Protocol

from .ast import Node


@dataclass(frozen=True, slots=True)
class RuntimeProfile:
    id: str
    name: str
    capabilities: frozenset[str]
    separator: str = ", "

    def supports(self, node: Node) -> bool:
        features = {node.feature} if node.feature else set()
        if node.dialect in ("~", "@", "!"):
            features.add("sampler")
        if node.feature in ("wildcard", "glob", "template") and "${" in node.name:
            features.add("variable")
        return features <= self.capabilities


@dataclass(frozen=True, slots=True)
class ModelProfile:
    id: str
    name: str
    base_family: str
    tokenizer: str
    lint_rules: tuple[str, ...] = ()
    recommended_order: tuple[tuple[str, ...], ...] = ()
    weight_step: float = 0.05
    separator: str | None = None
    tag_style: str = ""
    weight_guidance: str = ""


class TokenizerProvider(Protocol):
    def token_spans(self, text: str) -> tuple[tuple[int, int], ...]:
        """Provide character spans for tokens from a local tokenizer."""


def load_profiles(directory: Path | None = None) -> tuple[dict[str, RuntimeProfile], dict[str, ModelProfile]]:
    bundled = files("promptnote").joinpath("resources", "profiles", "defaults.json")
    sources = [bundled]
    if directory and directory.is_dir():
        sources.extend(sorted(directory.glob("*.json")))
    runtimes = {}
    models = {}
    for source in sources:
        data = json.loads(source.read_text(encoding="utf-8"))
        for item in data.get("runtimes", []):
            profile = RuntimeProfile(**{**item, "capabilities": frozenset(item["capabilities"])})
            runtimes[profile.id] = profile
        for item in data.get("models", []):
            profile = ModelProfile(
                **{
                    **item,
                    "lint_rules": tuple(item.get("lint_rules", ())),
                    "recommended_order": tuple(tuple(group) for group in item.get("recommended_order", ())),
                }
            )
            if not 0 < profile.weight_step <= 10 or not profile.id:
                raise ValueError(f"Invalid model profile in {source}: {profile.id}")
            models[profile.id] = profile
    return runtimes, models


RUNTIMES, MODELS = load_profiles()
