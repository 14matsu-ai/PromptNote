from random import Random

import pytest

from promptnote.core.ast import Kind, serialize
from promptnote.core.formatter import format_dynamic_prompt, normalize_commas, normalize_underscores, safe_fixes
from promptnote.core.lint import FragmentContext, Severity, apply_edits, describe
from promptnote.core.parser import parse
from promptnote.core.profiles import MODELS, RUNTIMES
from promptnote.core.semantic import TagInfo


def assert_spans(node, source):
    assert source[node.start_offset:node.end_offset] == node.raw_text
    if node.children:
        i = node.start_offset
        for child in node.children:
            assert child.start_offset == i
            assert_spans(child, source)
            i = child.end_offset
        assert node.end_offset == i


@pytest.mark.parametrize("source", [
    "", "  \r\n🙂\t日本語\u3000 ", r"\(\) \[\] \{\} \\ \#",
    "((smile:1.25)), [hair], BREAK, BREAKING", "[from:to:0.5] [to:.5] [from::0.5] [a|(b:1.1)]",
    "<lora:test:0.8> <hypernet:model:0.6> <future:name:opaque,bytes>",
    "<lora:thing:1:0.8:LBW=B:0,1;A=1;> embedding:name.pt",
    "/* {not|syntax},x */ // (unclosed\n# no orphan ]", "{a|{2$$ and $$b|__expression__}}",
    "{5::red|2::green|blue} __background/city__ __artist/**__",
    "${name?=!__expression__}${name:fallback} __template(name='value,x')__",
    "%{a ... picture$$a {dog|cat}}", "rubbish <custom payload> {node: a,b} [broken",
    "(" * 2000 + "x" + ")" * 2000, "([)]", "(<incomplete:stuff,a",
])
def test_round_trip_and_spans(source):
    document = parse(source)
    assert serialize(document) == source
    assert_spans(document, source)


def test_seeded_fuzz():
    rng = Random(303)
    atoms = list("()[]{}:,|=#<>\\_!%*$?🙂猫 \r\n") + ["__x__", "123", "BREAK", "/*", "//", "$$"]
    for _ in range(1500):
        source = "".join(rng.choices(atoms, k=rng.randrange(180)))
        document = parse(source)
        assert serialize(document) == source
        assert_spans(document, source)


def test_nested_syntax_and_capabilities():
    source = "((smile:1.25)), [from::0.5], [a|b], {a|{5::__wildcard__|c}}, <lora:a:1:0.8:LBW=B:1,0;>"
    document = parse(source, RUNTIMES["impact"])
    nodes = list(document.walk())
    assert {Kind.ATTENTION, Kind.WEIGHTED, Kind.SCHEDULE, Kind.ALTERNATING,
            Kind.CHOICE, Kind.WEIGHTED_CHOICE, Kind.WILDCARD, Kind.LORA} <= {n.kind for n in nodes}
    assert [n.weight for n in nodes if n.kind == Kind.WEIGHTED] == [1.25]
    assert dict(nodes[-1].arguments)["clip_weight"] == "0.8"
    issues = [document.raw_text[d.start:d.end] for d in describe(document, RUNTIMES["impact"])
              if d.rule_id == "COMFY001"]
    assert issues == ["[from::0.5]", "[a|b]"]


def test_lora_weights_depend_on_the_runtime():
    source = "<lora:test:0.7:1.2>"
    a1111 = parse(source, RUNTIMES["a1111"]).children[0]
    impact = parse(source, RUNTIMES["impact"]).children[0]
    assert a1111.weight == impact.weight == 0.7
    assert dict(a1111.arguments)["unet_weight"] == "1.2"
    assert dict(impact.arguments)["clip_weight"] == "1.2"
    assert dict(parse("<lora:test:0.8>", RUNTIMES["impact"]).children[0].arguments)["clip_weight"] == "0.8"
    named = parse("<lora:test:te=0.6:unet=1.2>", RUNTIMES["a1111"]).children[0]
    assert named.weight == 0.6 and dict(named.arguments)["unet_weight"] == "1.2"


def test_acceptance_for_anima():
    raw = "masterpiece,best quality,1girl,blue eyes,long hair"
    diagnostics = describe(parse(raw))
    assert len(diagnostics) == 4
    assert {d.rule_id for d in diagnostics} == {"ANIMA-COMMA-SPACE"}
    fixed = safe_fixes(raw, diagnostics)
    assert fixed == "masterpiece, best quality, 1girl, blue eyes, long hair"
    assert safe_fixes(fixed, describe(parse(fixed))) == fixed
    assert not describe(parse("masterpiece, best quality, score_7"))
    assert [d.rule_id for d in describe(parse("score_7"), model=MODELS["anima-aesthetic"])] == [
        "ANIMA-AESTHETIC-SCORE"
    ]


@pytest.mark.parametrize("source", [
    "<lora:test:1.0:0.8:LBW=B:1,1;>",
    "{foo,bar|baz}", "https://example.com/a,b", "reference https://example.com/a,b who",
    "// comment,x", "/* comment,x */", "# comment,x", r"\,literal",
    "<future payload:a,b>", "{custom: a,b}", "custom(a,b)", "3,000.25", "smile,",
    "${x=a,b}", "__template(value=foo,other=bar)__",
])
def test_formatter_preserves_opaque_content(source):
    assert normalize_commas(source, RUNTIMES["a1111-dp"]) == source


def test_styles_and_explicit_fixes():
    source = "tag ，  tag2,  tag3 ,tag4,,, tag5"
    fixed = normalize_commas(source, RUNTIMES["comfy"])
    assert fixed == "tag, tag2, tag3, tag4, tag5"
    assert normalize_commas(fixed, RUNTIMES["comfy"]) == fixed
    raw = "long_hair, artist name, hello\u3000world, (smile:1.5), smile, smile, ["
    data = {
        "long hair": TagInfo("long hair", "hair"),
        "artist name": TagInfo("artist name", "artist"),
    }
    findings = describe(parse(raw), dictionary=data)
    by_id = {item.rule_id: item for item in findings}
    assert len([d for d in findings if d.rule_id == "PN002"]) == 1
    assert by_id["PN001"].severity == Severity.ERROR
    assert by_id["ANIMA-FULLWIDTH-SPACE"].fix.replacement == "hello world"
    assert apply_edits(raw, [by_id["ANIMA-UNDERSCORE"].fix]).startswith("long hair")
    assert by_id["ANIMA-ARTIST-PREFIX"].fix.replacement == "@"
    assert not by_id["ANIMA-ARTIST-PREFIX"].batch_safe
    assert not describe(parse("hey,foo"), model=MODELS["sdxl"])
    assert not describe(parse("foo_bar"), underscore_allowlist=("foo_bar",))
    assert not describe(parse("hey,foo"), context=FragmentContext.DYNAMIC_TEMPLATE)
    assert not describe(parse("masterpiece, "), context=FragmentContext.PROMPT_FRAGMENT)
    assert describe(parse("hey,foo"), overrides={"ANIMA-COMMA-SPACE": "Error"})[0].severity == "Error"
    with pytest.raises(ValueError):
        apply_edits("becomes stale", [by_id["ANIMA-UNDERSCORE"].fix])


def test_dynamic_formatting_and_fullwidth_duplicate():
    raw = r"{foo,bar|{baz |qux}} {a\|b|c} {1$$ | $$one|two}"
    formatted = r"{foo,bar | {baz | qux}} {a\|b | c} {1$$ | $$one | two}"
    assert format_dynamic_prompt(raw, RUNTIMES["a1111-dp"]) == formatted
    assert format_dynamic_prompt(formatted, RUNTIMES["a1111-dp"]) == formatted
    assert format_dynamic_prompt(raw, RUNTIMES["comfy"]) == raw
    assert normalize_commas("tag，，foo", RUNTIMES["comfy"]) == "tag, foo"


def test_full_check_spans_and_underscore_cleanup():
    raw = "(blue_eyes,long_hair:1.2),score_7, o_o, keep_this, __eye_color__, <lora:file_name:0.7>"
    data = {tag: TagInfo(tag) for tag in ("blue_eyes", "long_hair", "keep_this", "score_7", "o_o")}
    assert not describe(parse(raw), model=MODELS["sdxl"])
    checked = describe(parse(raw), model=MODELS["sdxl"], check_spacing=True)
    assert [item.rule_id for item in checked] == ["ANIMA-COMMA-SPACE", "ANIMA-COMMA-SPACE"]
    fixed = safe_fixes(raw, checked)
    assert fixed.startswith("(blue_eyes, long_hair:1.2), score_7")
    fixed = normalize_underscores(parse(fixed), data, ("keep_this",))
    assert fixed == "(blue eyes, long hair:1.2), score_7, o_o, keep_this, __eye_color__, <lora:file_name:0.7>"
    excluded = "${value=long_hair}, {long_hair|blue_eyes}"
    assert normalize_underscores(parse(excluded), data) == "${value=long_hair}, {long hair|blue eyes}"
    assert not describe(parse("{foo,bar|baz}, https://example.com/a,b"), check_spacing=True)
    issues = describe(parse("(tag:1.2.3), <lora:foo:nope>\n<lora:unfinished"))
    assert [issue.message for issue in issues if issue.rule_id == "PN001"] == [
        "Invalid attention weight.", "Invalid LoRA weight.", "Unclosed network reference.",
    ]


def test_comma_cleanup_rechecks_duplicate_separators_inside_selection():
    before, after = "first,unchanged\r\n", "\r\nlast,unchanged"
    selected = "(blue eyes,,red hair:1.2) ,black boots，  smile"
    raw = before + selected + after
    fixed = normalize_commas(raw, RUNTIMES["a1111-dp"], selection=(len(before), len(before) + len(selected)))
    assert fixed == before + "(blue eyes, red hair:1.2), black boots, smile" + after


def test_comma_cleanup_selection_respects_boundaries():
    raw = "left,center,   right"
    assert normalize_commas(raw, RUNTIMES["comfy"], selection=(5, 14)) == raw
    assert normalize_commas(raw, RUNTIMES["comfy"], selection=(4, 5)) == "left, center,   right"


@pytest.mark.parametrize(("raw", "selected", "corrected"), [
    ("angry,,, gold hair,, anb,  ", "angry,,, gold hair,, anb,  ", "angry, gold hair, anb"),
    ("{calm|2::angry,,, gold hair,, anb, |sad}", "angry,,, gold hair,, anb, ", "angry, gold hair, anb"),
    ("{angry,,, gold hair,, anb,\r\n next|sad}", "angry,,, gold hair,, anb,", "angry, gold hair, anb,"),
    (r"angry,, \|, anb,", r"angry,, \|, anb,", r"angry, \|, anb"),
])
def test_selection_cleans_extra_commas_in_prompt_and_choices(raw, selected, corrected):
    first = raw.index(selected)
    last = first + len(selected)
    assert normalize_commas(raw, RUNTIMES["a1111-dp"], selection=(first, last)) == raw[:first] + corrected + raw[last:]


@pytest.mark.parametrize(("raw", "part"), [
    ("${style=blue eyes,red hair}", "blue eyes,red hair"),
    ("https://example.com/a,b", "a,b"),
    ("custom(blue eyes,red hair)", "blue eyes,red hair"),
    ("<lora:x:1:LBW=B:1,2;>", "1,2"),
])
def test_comma_cleanup_selection_uses_original_context(raw, part):
    first = raw.index(part)
    assert normalize_commas(raw, RUNTIMES["a1111-dp"], selection=(first, first + len(part))) == raw
