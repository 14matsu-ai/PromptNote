from promptnote.core.expansion import Sampler, Wildcard, expand, read_wildcard_file
from promptnote.core.profiles import RUNTIMES


DP = RUNTIMES["a1111-dp"]


def test_reproducible_nested_expansion():
    wc = {"expression": Wildcard.from_text("smile\nangry\n", "local:expression"),
          "portrait": Wildcard.from_text("${mood:neutral} portrait", "local:portrait")}
    raw = "${mood=!__expression__} {${mood}|__portrait__}, ${mood}"
    result = expand(raw, DP, wc, seed=42, count=10)
    assert result == expand(raw, DP, wc, seed=42, count=10)
    for item in result.outputs:
        first, second = item.split(", ")
        assert first.removesuffix(" portrait") == second
    assert result.references[0] == ("expression", wc["expression"].source, wc["expression"].digest)


def test_variables_templates_and_wrap():
    wc = {"scene": Wildcard.from_text("${sky?=night}${sky} in ${place:town}", "local")}
    text = "${sky=day}%{frame ...$$__scene(place=city)__}, ${place:forest}"
    assert expand(text, DP, wc).outputs == ("frame day in city, forest",)
    assert expand(r"{\@artist|other}", DP, sampler=Sampler.COMBINATORIAL).outputs == ("@artist", "other")


def test_combinatorial_cyclic_weighted_and_multi():
    raw = "{a|b} {1|2|3}"
    assert expand(raw, DP, sampler=Sampler.COMBINATORIAL).outputs == ("a 1", "a 2", "a 3", "b 1", "b 2", "b 3")
    assert expand(raw, DP, sampler=Sampler.CYCLIC, count=4).outputs == ("a 1", "b 2", "a 3", "b 1")
    assert expand("{0::a|2::b}", DP, seed=100).outputs == ("b",)
    wc = {"artist/a": Wildcard.from_text("a\nb", "internal"),
          "artist/sub/b": Wildcard.from_text("c", "internal")}
    result = expand("{2$$ and $$__artist/**__}", DP, wc, sampler=Sampler.COMBINATORIAL)
    assert result.outputs == ("a and b", "a and c", "b and c")
    assert result.estimated == 3
    result = expand("{x|y} " * 50, DP, sampler=Sampler.COMBINATORIAL, count=1, limit=5)
    assert result.truncated and len(result.outputs) == 5


def test_missing_cycles_and_runtime():
    wc = {"loop": Wildcard.from_text("__loop__", "test")}
    result = expand("__missing__ __loop__ ${undefined}", DP, wc)
    assert [item.rule_id for item in result.diagnostics] == ["DP001", "DP002", "DP003"]
    raw = " {a|b}, __foo__ "
    assert expand(raw, RUNTIMES["a1111"]).outputs == (raw,)
    assert expand(r"\{a|b\} // ignored", RUNTIMES["comfy"]).outputs == ("{a|b} ",)


def test_wildcard_file_and_digest(tmp_path):
    path = tmp_path / "wildcards.json"
    path.write_text('{"group":{"expression":["smile","angry"]}}', encoding="utf-8")
    source = read_wildcard_file(path)
    assert source["group/expression"].values == ("smile", "angry")
    result = expand("__group/expression__", DP, source, seed=10)
    assert result.references[0][2] == source["group/expression"].digest
import pytest



def test_variable_paths_and_parameter_expressions():
    wc = {"red": Wildcard.from_text("warm", "internal"),
          "blue": Wildcard.from_text("cool", "internal"),
          "template": Wildcard.from_text("${place}: ${mood}", "internal")}
    raw = r"${theme=red}__${theme}__, __template(place=city\, park,mood={bright|dim})__"
    outputs = expand(raw, DP, wc, sampler=Sampler.COMBINATORIAL)
    assert outputs.outputs == ("warm, city, park: bright", "warm, city, park: dim")
    assert expand("__${unknown:blue}__", DP, wc).outputs == ("cool",)
    assert expand("__${red}__", DP, wc).outputs == ("warm",)


def test_comfy_choices_keep_option_whitespace_and_artist_prefix():
    raw = r" before { @artist \| credit |alt} after "
    outputs = expand(raw, RUNTIMES["comfy"], sampler=Sampler.COMBINATORIAL)
    assert outputs.outputs == (" before  @artist | credit  after ", " before alt after ")
    assert not outputs.diagnostics


def test_yaml_wildcard(tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "example.yaml"
    path.write_text("group:\n  colors:\n    - red\n    - blue\n  mood: cheerful\n", encoding="utf-8")
    library = read_wildcard_file(path)
    assert expand("__group/colors__ __group/mood__", RUNTIMES["impact"], library,
                  sampler=Sampler.COMBINATORIAL).outputs == ("red cheerful", "blue cheerful")
