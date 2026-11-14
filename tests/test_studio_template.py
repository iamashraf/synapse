from typing import get_args

import pytest
from pydantic import ValidationError

from synapse.flow import model, validate
from synapse.flow.catalogue import DEFAULT
from synapse.flow.model import STEP_ID, FlowDoc
from synapse.studio.blocks import template as t
from synapse.studio.blocks.common import BlockError

MENU = {"prompt_line": "GREETING", "options": {"card": ["my card", "lost card"], "other": ["something else"]},
        "tries": 2, "timeout_s": 30}
CONFIRMED = {"agent": "lost_card", "tool": "request_freeze", "entry_line": "GREETING", "max_turns": 50, "timeout_s": 600}


def tdef(kind, params, name="blk"):
    return t.TemplateDef(name=name, title="A block", kind=kind, params=params)


def codes(d):
    return {i.code for i in t.validate_template(d, DEFAULT)}


def test_choice_menu_expands_to_one_collect_step():
    x = t.expand(tdef("choice_menu", MENU), prefix="m", targets={"choice_card": "a", "choice_other": "b", "unclear": "c", "timeout": "d"}, cat=DEFAULT)
    assert x.entry == "m_menu" and list(x.steps) == ["m_menu"]
    s = x.steps["m_menu"]
    assert isinstance(s, model.CollectStep) and s.slot == "choice" and s.on == {"choice_card": "a", "choice_other": "b", "unclear": "c", "timeout": "d"}
    assert x.needs == ("choice_card", "choice_other", "unclear", "timeout")


def test_choice_menu_needs_every_label_unclear_and_timeout():
    with pytest.raises(BlockError) as e:
        t.expand(tdef("choice_menu", MENU), prefix="m", targets={"choice_card": "a", "unclear": "c", "timeout": "d"}, cat=DEFAULT)
    assert {i.code for i in e.value.issues} == {"target_missing"}
    with pytest.raises(BlockError) as e:
        t.expand(tdef("choice_menu", MENU), prefix="m", targets={"choice_card": "a", "choice_other": "b", "unclear": "c", "timeout": "d", "extra": "e"}, cat=DEFAULT)
    assert {i.code for i in e.value.issues} == {"target_unknown"}


def test_confirmed_action_expands_agent_and_confirm_steps():
    x = t.expand(tdef("confirmed_action", CONFIRMED), prefix="frz", targets={"timeout": "bye", "max_turns": "bye"}, cat=DEFAULT)
    assert x.entry == "frz_agent" and set(x.steps) == {"frz_agent", "frz_confirm"} and x.needs == ("timeout", "max_turns")
    a = x.steps["frz_agent"]
    assert isinstance(a, model.AgentStep) and a.tools == ["request_freeze"] and a.on["confirm_request_freeze"] == "frz_confirm"
    assert isinstance(x.steps["frz_confirm"], model.ConfirmStep)


def test_confirmed_action_confirm_returns_to_agent_on_every_event():
    x = t.expand(tdef("confirmed_action", CONFIRMED), prefix="frz", targets={"timeout": "bye", "max_turns": "bye"}, cat=DEFAULT)
    assert x.steps["frz_confirm"].on == {e: "frz_agent" for e in ("yes", "no", "unclear", "failed", "timeout")}


def test_confirmed_action_takes_optional_handoffs():
    x = t.expand(tdef("confirmed_action", CONFIRMED), prefix="frz", targets={"timeout": "b", "max_turns": "b", "handoff_front_door": "fd"}, cat=DEFAULT)
    assert x.steps["frz_agent"].on["handoff_front_door"] == "fd"


def test_confirmed_action_in_a_stub_flow_passes_4b_validate_structure_and_policy():
    x = t.expand(tdef("confirmed_action", CONFIRMED), prefix="frz", targets={"timeout": "bye", "max_turns": "bye"}, cat=DEFAULT)
    steps = {k: v.model_dump(mode="json") for k, v in x.steps.items()}
    steps["bye"] = {"type": "end"}
    doc = FlowDoc.model_validate({"schema": 1, "flow": "stub", "start": x.entry, "steps": steps})
    report = validate.validate(doc, DEFAULT)
    assert report.ok, report.issues


def test_confirmed_action_refuses_read_only_tool():
    assert "tool_not_state_changing" in codes(tdef("confirmed_action", {**CONFIRMED, "tool": "list_cards"}))
    assert "tool_unknown" in codes(tdef("confirmed_action", {**CONFIRMED, "tool": "no_such_tool"}))
    assert "tool_not_for_agent" in codes(tdef("confirmed_action", {**CONFIRMED, "agent": "front_door"}))


def test_expand_unknown_line_refused():
    assert "unknown_line" in codes(tdef("choice_menu", {**MENU, "prompt_line": "NO_SUCH_LINE"}))
    assert "unknown_line" in codes(tdef("say_then", {"line": "NOPE", "timeout_s": 10}))
    assert "unknown_line" in codes(tdef("end_call", {"line": "NOPE"}))
    assert "unknown_line" in codes(tdef("confirmed_action", {**CONFIRMED, "entry_line": "NOPE"}))


def test_phrase_charset_refused():
    for bad in ("Upper", "digit 1", "semi;colon", "x" * 41):
        assert "param_invalid" in codes(tdef("choice_menu", {**MENU, "options": {"card": [bad], "other": ["ok"]}}))


def test_reserved_label_refused():
    assert "label_reserved" in codes(tdef("choice_menu", {**MENU, "options": {"unclear": ["a"], "other": ["b"]}}))


def test_prefix_pattern_and_step_id_length():
    for bad in ("", "A", "1a", "a" * 11, "a-b"):
        with pytest.raises(BlockError) as e:
            t.expand(tdef("end_call", {"line": "GREETING"}), prefix=bad, targets={}, cat=DEFAULT)
        assert e.value.issues[0].code == "prefix_invalid"
    x = t.expand(tdef("confirmed_action", CONFIRMED), prefix="a" * 10, targets={"timeout": "b", "max_turns": "b"}, cat=DEFAULT)
    assert all(STEP_ID.fullmatch(k) for k in x.steps)


def test_target_value_must_be_a_step_id():
    with pytest.raises(BlockError) as e:
        t.expand(tdef("say_then", {"line": "GREETING", "timeout_s": 10}), prefix="s", targets={"ok": "Not Ok", "timeout": "x"}, cat=DEFAULT)
    assert e.value.issues[0].code == "target_invalid"


def test_expand_is_pure():
    d = tdef("choice_menu", MENU)
    tg = {"choice_card": "a", "choice_other": "b", "unclear": "c", "timeout": "d"}
    assert t.expand(d, prefix="m", targets=tg, cat=DEFAULT) == t.expand(d, prefix="m", targets=tg, cat=DEFAULT)
    assert tg == {"choice_card": "a", "choice_other": "b", "unclear": "c", "timeout": "d"}


def test_say_then_end_call_lookup_then_expand():
    s = t.expand(tdef("say_then", {"line": "GREETING", "required": True, "timeout_s": 10}), prefix="s", targets={"ok": "a", "timeout": "b"}, cat=DEFAULT)
    assert s.steps["s_say"].required is True and s.needs == ("ok", "timeout")
    e = t.expand(tdef("end_call", {"line": "MODEL_CLOSING"}), prefix="e", targets={}, cat=DEFAULT)
    assert isinstance(e.steps["e_end"], model.EndStep) and e.needs == () and e.entry == "e_end"
    lk = t.expand(tdef("lookup_then", {"action": "list_cards", "timeout_s": 20}), prefix="l", targets={"ok": "a", "refused": "b", "error": "c"}, cat=DEFAULT)
    assert isinstance(lk.steps["l_lookup"], model.ActionStep) and lk.needs == ("ok", "refused", "error")
    assert "action_not_runnable" in codes(tdef("lookup_then", {"action": "freeze_card", "timeout_s": 20}))


def test_unknown_kind_refused():
    with pytest.raises(ValidationError):
        tdef("loop_forever", {})


def test_extra_param_refused():
    assert "param_invalid" in codes(tdef("end_call", {"line": "GREETING", "url": "x"}))
    assert "param_invalid" in codes(tdef("say_then", {"line": "GREETING"}))  # a required param missing


def test_issue_messages_do_not_echo_values():
    for i in t.validate_template(tdef("choice_menu", {**MENU, "options": {"card": ["Zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"], "other": ["ok"]}}), DEFAULT):
        assert "Zzzz" not in i.message and len(i.message) <= 80


def test_no_template_step_type_exists():
    members = get_args(get_args(model.Step)[0])
    assert "template" not in {get_args(m.model_fields["type"].annotation)[0] for m in members}
