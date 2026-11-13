import copy
import hashlib
import json

import pytest
import yaml

from synapse.flow import loader
from synapse.flow.loader import FlowFormatError, canonical, load_file, load_text, sha256

EXAMPLE = """\
schema: 1
flow: lost_card_line          # [a-z][a-z0-9_]{0,31}
description: Front door, then the lost-card team.
start: front
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_lost_card: lost_card, timeout: bye, max_turns: bye}
  lost_card:
    type: agent
    agent: lost_card
    tools: [list_cards, request_freeze, recall_memory]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_front_door: front, confirm_request_freeze: freeze_confirm, timeout: bye, max_turns: bye}
  freeze_confirm:
    type: confirm
    action: request_freeze
    timeout_s: 120
    on: {yes: lost_card, no: lost_card, unclear: lost_card, failed: lost_card, timeout: lost_card}
  bye: {type: end}
"""


def example_data() -> dict:
    return yaml.load(EXAMPLE, Loader=loader._StrictLoader)  # plain data for building variants


def load_data(data: dict):
    return load_text(json.dumps(data), fmt="json")


def refused(text: str, rule: str, fmt: str = "yaml") -> FlowFormatError:
    with pytest.raises(FlowFormatError) as e:
        load_text(text, fmt=fmt)
    assert str(e.value).startswith(rule), str(e.value)
    return e.value


def collect_flow(options: dict, label: str = "card") -> dict:
    d = example_data()
    d["steps"]["menu"] = {"type": "collect", "slot": "choice", "options": options, "prompt_line": "GREETING",
                          "tries": 2, "timeout_s": 30, "on": {}}
    return d


def test_example_flow_loads():
    doc = load_text(EXAMPLE, fmt="yaml")
    assert doc.flow == "lost_card_line" and doc.start == "front" and len(doc.steps) == 4
    assert doc.steps["freeze_confirm"].on["yes"] == "lost_card"  # bare yes and no stay strings


def test_json_and_yaml_give_same_sha():
    assert sha256(load_text(json.dumps(example_data()), fmt="json")) == sha256(load_text(EXAMPLE, fmt="yaml"))


def test_reformatting_does_not_change_sha():
    d = example_data()
    reordered = dict(reversed(list(d.items())))
    reordered["steps"] = dict(reversed(list(d["steps"].items())))
    text = yaml.safe_dump(reordered, indent=4, default_flow_style=False, sort_keys=False)
    assert sha256(load_text(text, fmt="yaml")) == sha256(load_text(EXAMPLE, fmt="yaml"))


def test_omitted_default_and_explicit_default_same_sha():
    d = example_data()
    del d["steps"]["freeze_confirm"]["timeout_s"]
    assert sha256(load_data(d)) == sha256(load_text(EXAMPLE, fmt="yaml"))
    d2 = example_data()
    d2["description"] = ""
    d3 = copy.deepcopy(d2)
    del d3["description"]
    assert sha256(load_data(d2)) == sha256(load_data(d3))


def test_canonical_form_is_pinned():
    text = ('{"schema":1,"flow":"f","start":"a","steps":{"a":{"type":"end"}}}')
    doc = load_text(text, fmt="json")
    pinned = (b'{"description":"","flow":"f","schema":1,"start":"a",'
              b'"steps":{"a":{"line":null,"on":{},"type":"end"}}}')
    assert canonical(doc) == pinned
    assert sha256(doc) == hashlib.sha256(pinned).hexdigest()
    assert sha256(doc) == "90b2fc22037d82e864d5820fc501deeb5a5fdc2b8f77d457761a2b4f841633ab"


def test_phrase_charset_refused():
    for bad in ("Card", "card!", "ca$rd", "{{x}}", "kaarté", "a\nb"):
        refused(json.dumps(collect_flow({"card": [bad], "other": ["no"]})), "schema", "json")


def test_option_label_must_match_event_pattern():
    for bad in ("Card", "1card", "ca rd", "a" * 33, "café"):
        refused(json.dumps(collect_flow({bad: ["x"], "other": ["y"]})), "schema", "json")


def test_more_than_6_phrases_refused():
    refused(json.dumps(collect_flow({"card": list("abcdefg"), "other": ["y"]})), "schema", "json")
    load_data(collect_flow({"card": list("abcdef"), "other": ["y"]}))


def test_option_count_bounds():
    refused(json.dumps(collect_flow({"card": ["x"]})), "schema", "json")
    refused(json.dumps(collect_flow({f"o{i}": ["x"] for i in range(7)})), "schema", "json")


def test_extra_field_refused():
    d = example_data()
    d["steps"]["bye"]["surprise"] = 1
    e = refused(json.dumps(d), "schema", "json")
    assert "surprise" in str(e)
    d = example_data()
    d["extra"] = 1
    refused(json.dumps(d), "schema", "json")


def test_yaml_alias_refused():
    refused(EXAMPLE.replace("tools: [list_cards, request_freeze, recall_memory]", "tools: *t").replace(
        "tools: [check_verification]", "tools: &t [check_verification]"), "anchor_refused")
    refused("a: &x 1\nb: *x\n", "anchor_refused")


def test_yaml_anchor_refused():
    refused("schema: &s 1\n", "anchor_refused")


def test_alias_without_anchor_in_text_still_names_rule():
    # an alias to an undefined anchor is refused as an alias before the composer looks for the anchor
    refused("a: *x\n", "alias_refused")


def test_yaml_tag_refused():
    refused("flow: !!python/object/apply:os.system ['echo x']\n", "tag_refused")
    refused("flow: !custom x\n", "tag_refused")
    refused("flow: !!binary aGk=\n", "tag_refused")
    refused("flow: !!set {a}\n", "tag_refused")


def test_yaml_merge_key_refused():
    refused("a: {b: 1}\nc:\n  <<: {b: 2}\n", "tag_refused")


def test_duplicate_key_refused():
    refused("schema: 1\nschema: 1\n", "duplicate_key")
    refused('{"a": 1, "a": 2}', "duplicate_key", "json")
    d = example_data()
    text = EXAMPLE.replace("  bye: {type: end}\n", "  bye: {type: end}\n  bye: {type: end}\n")
    refused(text, "duplicate_key")
    assert d  # example untouched


def test_unquoted_no_is_not_false():
    # pinned: a bare yes/no/on/off loads as the string, so an event named `no` works and is never False
    data = yaml.load("on: {yes: a, no: b, 'off': c}", Loader=loader._StrictLoader)
    assert data == {"on": {"yes": "a", "no": "b", "off": "c"}}
    assert yaml.load("[true, false, no]", Loader=loader._StrictLoader) == [True, False, "no"]


def test_non_string_key_refused():
    refused("1: a\n", "non_string_key")
    refused("true: a\n", "non_string_key")
    refused("~: a\n", "non_string_key")
    refused("? [a]\n: b\n", "non_string_key")


def test_file_over_64kib_refused(tmp_path):
    big = "schema: 1\nflow: f\ndescription: x\n" + "# " + "a" * 70000 + "\n"
    refused(big, "file_too_large")
    p = tmp_path / "f.yaml"
    p.write_text(big)
    with pytest.raises(FlowFormatError, match="^file_too_large"):
        load_file(p)


def test_file_exactly_at_limit_is_parsed_not_size_refused():
    pad = "#" * (65536 - len(EXAMPLE) - 1) + "\n"
    assert len((EXAMPLE + pad).encode()) == 65536
    load_text(EXAMPLE + pad, fmt="yaml")


def test_depth_over_6_refused():
    deep = "a: " + "[" * 7 + "]" * 7
    refused(deep, "depth_exceeded")
    refused('{"a":' + "[" * 7 + "]" * 7 + "}", "depth_exceeded", "json")
    refused("[" * 5000 + "]" * 5000, "depth_exceeded")
    refused("[" * 5000 + "]" * 5000, "depth_exceeded", "json")


def test_depth_at_limit_is_not_depth_refused():
    # six levels of nesting pass the depth rule and fail later, on the schema
    refused("a: [[[[[1]]]]]", "schema")
    refused('{"a":[[[[[1]]]]]}', "schema", "json")


def test_41_steps_refused():
    d = example_data()
    d["steps"] = {f"s{i}": {"type": "end"} for i in range(41)}
    d["start"] = "s0"
    refused(json.dumps(d), "schema", "json")
    d["steps"].pop("s40")
    load_data(d)


def test_bad_step_id_refused():
    for bad in ("Front", "1a", "a" * 25, "١a", "a١", "a b", "a-b", "front\n"):
        d = example_data()
        d["steps"][bad] = {"type": "end"}
        refused(json.dumps(d), "schema", "json")
    d = example_data()
    d["steps"]["a" * 24] = {"type": "end"}
    load_data(d)


def test_bad_target_id_refused():
    d = example_data()
    d["steps"]["front"]["on"]["timeout"] = "Bye"
    refused(json.dumps(d), "schema", "json")


def test_description_over_200_refused():
    d = example_data()
    d["description"] = "x" * 201
    refused(json.dumps(d), "schema", "json")
    d["description"] = "x" * 200
    load_data(d)
    d["description"] = "a\nb"
    refused(json.dumps(d), "schema", "json")


def test_unknown_step_type_refused():
    d = example_data()
    d["steps"]["bye"] = {"type": "teleport"}
    refused(json.dumps(d), "schema", "json")
    d["steps"]["bye"] = {}
    refused(json.dumps(d), "schema", "json")


def test_strict_types_refuse_coercion():
    d = example_data()
    d["steps"]["front"]["max_turns"] = "200"
    refused(json.dumps(d), "schema", "json")
    d = example_data()
    d["steps"]["front"]["max_turns"] = True
    refused(json.dumps(d), "schema", "json")
    d = example_data()
    d["steps"]["front"]["max_turns"] = 200.0
    refused(json.dumps(d), "schema", "json")
    d = example_data()
    d["steps"]["front"]["max_turns"] = 501
    refused(json.dumps(d), "schema", "json")
    d = example_data()
    d["steps"]["front"]["tools"] = ["x"] * 13
    refused(json.dumps(d), "schema", "json")


def test_schema_version_must_be_1():
    d = example_data()
    d["schema"] = 2
    refused(json.dumps(d), "schema", "json")


def test_not_a_mapping_and_syntax_errors():
    refused("- a\n- b\n", "not_a_mapping")
    refused("", "not_a_mapping")
    refused("a: [", "yaml_syntax")
    refused("{", "json_syntax", "json")
    refused('{"a": NaN}', "json_constant", "json")
    refused("a: 1\n---\nb: 2\n", "yaml_syntax")


def test_unknown_format_refused():
    with pytest.raises(FlowFormatError, match="^format_unknown"):
        load_text("{}", fmt="toml")  # type: ignore[arg-type]


def test_error_message_never_echoes_long_value():
    long = "Q" * 300
    d = example_data()
    d["flow"] = long
    d["steps"]["front"][long] = 1
    d["steps"][long] = {"type": long}
    for text, fmt in ((json.dumps(d), "json"), (yaml.safe_dump(d), "yaml"),
                      (f"{long}: 1\n", "yaml"), (f"flow: !{long} x\n", "yaml"), (f'{{"{long}": 1, "{long}": 2}}', "json")):
        with pytest.raises(FlowFormatError) as e:
            load_text(text, fmt=fmt)
        assert all(len(w) <= 40 for w in str(e.value).split()), str(e.value)
        assert long[:30] not in str(e.value)


def test_load_file_returns_bytes_read(tmp_path):
    p = tmp_path / "f.yaml"
    p.write_text(EXAMPLE)
    doc, raw = load_file(p)
    assert raw == EXAMPLE.encode() and doc.flow == "lost_card_line"
    j = tmp_path / "f.json"
    j.write_text(json.dumps(example_data()))
    assert sha256(load_file(j)[0]) == sha256(doc)


def test_load_file_refusals(tmp_path):
    with pytest.raises(FlowFormatError, match="^unreadable"):
        load_file(tmp_path / "missing.yaml")
    (tmp_path / "f.txt").write_text(EXAMPLE)
    with pytest.raises(FlowFormatError, match="^format_unknown"):
        load_file(tmp_path / "f.txt")
    (tmp_path / "b.yaml").write_bytes(b"\xff\xfe")
    with pytest.raises(FlowFormatError, match="^not_utf8"):
        load_file(tmp_path / "b.yaml")
