from dataclasses import dataclass, field
from enum import StrEnum
from fnmatch import translate
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
from random import Random
import re

from .ast import Kind, Node
from .lint import Diagnostic, Severity
from .parser import parse
from .profiles import RuntimeProfile


class Sampler(StrEnum):
    RANDOM = "Random"
    COMBINATORIAL = "Combinatorial"
    CYCLIC = "Cyclic"


@dataclass(frozen=True, slots=True)
class Wildcard:
    values: tuple[str, ...]
    source: str
    digest: str

    @classmethod
    def from_text(cls, text: str, source: str) -> "Wildcard":
        values = tuple(line.strip() for line in text.splitlines()
                       if line.strip() and not line.lstrip().startswith("#"))
        return cls(values, source, sha256(text.encode("utf-8")).hexdigest())


def read_wildcard_file(path: Path) -> dict[str, Wildcard]:
    data = path.read_bytes()
    text = data.decode("utf-8-sig")
    digest = sha256(data).hexdigest()
    if path.suffix.lower() == ".txt":
        return {path.stem: Wildcard(Wildcard.from_text(text, str(path)).values, str(path), digest)}
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as error:
            raise ValueError("Install the PromptNote yaml extra to import YAML wildcards.") from error
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise ValueError(str(error)) from error
    else:
        parsed = json.loads(text)
    entries = {}
    visited = set()

    def visit(value, name, depth=0):
        if depth >= 32 or id(value) in visited:
            return
        if isinstance(value, dict):
            visited.add(id(value))
            for key, nested in value.items():
                if isinstance(key, str) and key.strip():
                    visit(nested, f"{name}/{key}" if name else key, depth + 1)
            visited.remove(id(value))
        elif name:
            options = (value,) if isinstance(value, str) else value if isinstance(value, list) else ()
            options = tuple(item for item in options if isinstance(item, str) and item.strip())
            if options:
                entries[name] = Wildcard(options, str(path), digest)

    visit(parsed, "" if isinstance(parsed, dict) else path.stem)
    if not entries:
        raise ValueError("The file does not contain any wildcard lists.")
    return entries


@dataclass(frozen=True, slots=True)
class Expansion:
    outputs: tuple[str, ...]
    seed: int
    runtime: str
    sampler: Sampler
    references: tuple[tuple[str, str, str], ...]
    diagnostics: tuple[Diagnostic, ...]
    truncated: bool
    estimated: int | None
    trace: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Candidate:
    nodes: tuple[Node, ...] = ()
    weight: float = 1.0
    wildcard: str = ""
    index: int = 0


@dataclass
class _Engine:
    runtime: RuntimeProfile
    wildcards: dict[str, Wildcard]
    seed: int
    sampler: Sampler
    limit: int
    references: dict[str, Wildcard] = field(default_factory=dict)
    issues: dict[tuple[str, str], Diagnostic] = field(default_factory=dict)
    cycles: dict[tuple, int] = field(default_factory=dict)
    wildcard_nodes: dict[tuple[str, int], tuple[Node, ...]] = field(default_factory=dict)
    trace: list[tuple[str, str, str]] = field(default_factory=list)
    depth_limit: int = 32

    def __post_init__(self):
        self.rng = Random(self.seed)

    def problem(self, node, rule, message):
        self.issues.setdefault((rule, message), Diagnostic(rule, Severity.WARNING, message,
                                                        node.start_offset, node.end_offset))

    def note(self, node, stage, text):
        if len(self.trace) < 200:
            self.trace.append((stage, node.raw_text, text))

    def sequence(self, nodes, initial, scope=()):
        states = [("", initial)]
        chunks = []
        for node in nodes:
            if node.kind not in EVALUATED and not node.children:
                chunks.append(node.raw_text)
                continue
            prefix = "".join(chunks)
            chunks.clear()
            next_states = []
            for base, bindings in states:
                for text, result in self.evaluate(node, bindings, scope):
                    next_states.append((base + prefix + text, result))
                    if len(next_states) >= self.limit:
                        break
                if len(next_states) >= self.limit:
                    break
            states = next_states
        suffix = "".join(chunks)
        return [(base + suffix, bindings) for base, bindings in states]

    def evaluate(self, node, bindings, scope):
        kind = node.kind
        if len(scope) > self.depth_limit:
            self.problem(node, "DP002", "Expansion nesting limit exceeded.")
            yield node.raw_text, bindings
        elif kind in DYNAMICS and not self.runtime.supports(node):
            self.problem(node, "COMFY001", f"{node.kind.value} may be inactive in {self.runtime.name}.")
            yield node.raw_text, bindings
        elif kind == Kind.COMMENT:
            yield ("" if node.feature in self.runtime.capabilities else node.raw_text), bindings
        elif kind == Kind.ESCAPE:
            escapes = {"{", "}", "|"} if self.runtime.id == "comfy" else {"#", "@", "!", "~", "{", "}", "|", "$", "%", "_", "\\"}
            value = node.raw_text[1:]
            yield (value if "choice" in self.runtime.capabilities and value in escapes else node.raw_text), bindings
        elif kind in (Kind.CHOICE, Kind.WEIGHTED_CHOICE, Kind.MULTI):
            yield from self.choice(node, bindings, scope)
        elif kind in (Kind.WILDCARD, Kind.GLOB, Kind.TEMPLATE):
            args = {key: parse(value, self.runtime).children for key, value in node.arguments}
            scoped = {**bindings, **args} if kind == Kind.TEMPLATE else bindings
            pool = self.wildcard_candidates(node, bindings, scope)
            if not pool:
                yield node.raw_text, bindings
                return
            for (item,) in self.select(node, pool, scope):
                for text, updated in self.render(item, scoped, scope):
                    self.note(node, "Wildcard", text)
                    yield text, bindings if kind == Kind.TEMPLATE else updated
        elif kind in (Kind.VARIABLE, Kind.ASSIGN):
            yield from self.variable(node, bindings, scope)
        elif kind == Kind.WRAP:
            wrapper, body = [part for part in node.children if part.kind == Kind.OPTION]
            for outer, updated in self.sequence(wrapper.children, bindings, scope):
                for inner, result in self.sequence(body.children, updated, scope):
                    text = re.sub(r"\.\.\.|…|⋯", lambda _: inner.strip(), outer.strip())
                    self.note(node, "Wrap", text)
                    yield text, result
        elif node.children:
            yield from self.sequence(node.children, bindings, scope)
        else:
            yield node.raw_text, bindings

    def variable(self, node, bindings, scope):
        args = dict(node.arguments)
        option = next((part for part in node.children if part.kind == Kind.OPTION), None)
        marker = ("var", node.name)
        if node.kind == Kind.ASSIGN:
            if args["operator"] == "?=" and node.name in bindings:
                yield "", bindings
            elif args["immediate"] == "True":
                for value, updated in self.sequence(option.children, bindings, (*scope, marker)):
                    self.note(node, "Variable", value.strip())
                    yield "", {**updated, node.name: value.strip()}
            else:
                yield "", {**bindings, node.name: option.children}
            return
        if marker in scope:
            self.problem(node, "DP002", f"Circular variable reference: {node.name}")
            yield node.raw_text, bindings
            return
        if node.name in bindings:
            value = bindings[node.name]
        elif option is not None:
            value = option.children
        else:
            self.problem(node, "DP003", f"Undefined variable: {node.name}")
            yield node.raw_text, bindings
            return
        outputs = [(value, bindings)] if isinstance(value, str) else self.sequence(value, bindings, (*scope, marker))
        for text, updated in outputs:
            self.note(node, "Variable", text.strip())
            yield text.strip(), updated

    def wildcard_candidates(self, node, bindings, scope):
        paths = [node.name]
        if "${" in node.name:
            path_nodes = parse(node.name, self.runtime).children
            defaults = {part.name: part.name for part in path_nodes
                        if part.kind == Kind.VARIABLE and not any(c.kind == Kind.OPTION for c in part.children)}
            paths = [text for text, _ in self.sequence(path_nodes, {**defaults, **bindings},
                                                       (*scope, ("path", node.name)))]
        names = {}
        for path in paths:
            pattern = path.casefold()
            if "*" in pattern or "?" in pattern:
                matcher = re.compile(translate(pattern))
                names.update((name, None) for name in self.wildcards if matcher.fullmatch(name))
            elif pattern in self.wildcards:
                names[pattern] = None
        if not names:
            self.problem(node, "DP001", f"Wildcard not found: {node.name}")
            return []
        pool = []
        for name in names:
            if any(part[0] == "wc" and part[1] == name for part in scope):
                self.problem(node, "DP002", f"Circular wildcard reference: {name}")
                continue
            wildcard = self.wildcards[name]
            self.references[name] = wildcard
            pool.extend(Candidate(wildcard=name, index=index) for index in range(len(wildcard.values)))
        if not pool and all(not self.wildcards[name].values for name in names):
            self.problem(node, "DP001", f"Wildcard has no values: {node.name}")
        return pool

    def render(self, item, bindings, scope):
        if item.wildcard:
            cache_key = item.wildcard, item.index
            if cache_key not in self.wildcard_nodes:
                text = self.wildcards[item.wildcard].values[item.index]
                self.wildcard_nodes[cache_key] = parse(text, self.runtime).children
            return self.sequence(self.wildcard_nodes[cache_key], bindings, (*scope, ("wc", *cache_key)))
        return self.sequence(item.nodes, bindings, scope)

    def choice(self, node, bindings, scope):
        args = dict(node.arguments)
        options = [child for child in node.children if child.kind == Kind.OPTION]
        pool = []
        nested_wc = False
        for option in options:
            children = option.children[2:] if option.weight is not None else option.children
            significant = [part for part in children if part.kind != Kind.SPACE]
            if node.kind == Kind.MULTI and len(significant) == 1 and significant[0].kind in (Kind.WILDCARD, Kind.GLOB):
                ref = significant[0]
                if self.runtime.supports(ref):
                    pool.extend(self.wildcard_candidates(ref, bindings, scope))
                    nested_wc = True
                    continue
            pool.append(Candidate(children, option.weight if option.weight is not None else 1.0))
        if not pool and nested_wc:
            yield node.raw_text, bindings
            return
        separator = args.get("separator", ", ")
        for selection in self.select(node, pool, scope):
            parts = [([], bindings)]
            for item in selection:
                next_parts = []
                for values, env in parts:
                    for text, updated in self.render(item, env, scope):
                        value = text if self.runtime.id == "comfy" else text.strip()
                        next_parts.append(([*values, value], updated))
                        if len(next_parts) >= self.limit:
                            break
                    if len(next_parts) >= self.limit:
                        break
                parts = next_parts
            for values, updated in parts:
                text = separator.join(values)
                self.note(node, "Choice", text)
                yield text, updated

    def select(self, node, pool, scope):
        low = high = min(1, len(pool))
        if node.kind == Kind.MULTI:
            args = dict(node.arguments)
            low = min(int(args["min"]), len(pool))
            high = max(low, min(int(args["max"]) if args["max"] else len(pool), len(pool)))
        sampler = {"~": Sampler.RANDOM, "@": Sampler.CYCLIC, "!": Sampler.COMBINATORIAL}.get(node.dialect, self.sampler)
        if sampler == Sampler.COMBINATORIAL:
            for size in range(low, high + 1):
                yield from combinations(pool, size)
            return
        if sampler == Sampler.CYCLIC:
            key = (scope, node.start_offset, node.raw_text)
            i = self.cycles.get(key, 0)
            size = low + i % (high - low + 1)
            self.cycles[key] = i + 1
            yield tuple(pool[(i + offset) % len(pool)] for offset in range(size))
            return
        candidates = list(pool)
        size = self.rng.randint(low, high) if high != low else low
        selected = []
        for _ in range(size):
            max_weight = max(item.weight for item in candidates)
            weights = [item.weight / max_weight for item in candidates] if max_weight else None
            index = self.rng.choices(range(len(candidates)), weights=weights)[0]
            selected.append(candidates.pop(index))
        yield tuple(selected)


DYNAMICS = {Kind.CHOICE, Kind.WEIGHTED_CHOICE, Kind.MULTI, Kind.WILDCARD, Kind.GLOB, Kind.ASSIGN,
            Kind.VARIABLE, Kind.TEMPLATE, Kind.WRAP}
EVALUATED = DYNAMICS | {Kind.ESCAPE, Kind.COMMENT}


def expand(text: str, runtime: RuntimeProfile, wildcards: dict[str, Wildcard] | None = None, *,
           seed: int = 0, sampler: Sampler = Sampler.RANDOM, count: int = 1,
           limit: int = 100) -> Expansion:
    if not 1 <= limit <= 1000 or not 1 <= count <= limit:
        raise ValueError("Invalid preview count or expansion limit.")
    resources = {name.casefold(): value for name, value in
                 sorted((wildcards or {}).items(), key=lambda item: item[0].casefold())}
    engine = _Engine(runtime, resources, seed, sampler, limit + 1)
    nodes = parse(text, runtime).children
    outputs = []
    for _ in range(1 if sampler == Sampler.COMBINATORIAL else count):
        states = engine.sequence(nodes, {})
        outputs.extend(value for value, _ in states[:limit - len(outputs) + 1])
        if len(outputs) > limit:
            break
    refs = tuple((name, wildcard.source, wildcard.digest) for name, wildcard in sorted(engine.references.items()))
    values = tuple(outputs[:limit])
    if runtime.id != "comfy" and any(node.kind in DYNAMICS and runtime.supports(node) for node in nodes):
        values = tuple(value.strip() for value in values)
    truncated = len(outputs) > limit
    estimated = len(outputs) if sampler == Sampler.COMBINATORIAL and not truncated else None
    return Expansion(values, seed, runtime.id, sampler, refs, tuple(engine.issues.values()),
                     truncated, estimated, tuple(engine.trace))
