import dataclasses
from dataclasses import replace

import pytest

from flow_fixtures import mutate
from synapse import specialists
from synapse.flow.catalogue import DEFAULT, Catalogue, Tool
from synapse.flow.validate import validate, validate_policy, validate_structure


def steps(d):
    return d["steps"]


def issues(doc, cat=DEFAULT, **kw):
    return [(i.code, i.step) for i in validate_policy(doc, cat, **kw)]


@pytest.fixture
def money(monkeypatch):
    """A catalogue with one more runnable, state-changing action, and a policy that lets lost_card run it."""
    monkeypatch.setattr(specialists, "SPECIALISTS", (replace(
        specialists.SPECIALISTS[0], actions=specialists.SPECIALISTS[0].actions | {"move_money"}),))
    return Catalogue(tools=DEFAULT.tools + (Tool("move_money", frozenset({"lost_card"}), frozenset({"move_money"})),),
                     line_ids=DEFAULT.line_ids, runnable_actions=DEFAULT.runnable_actions | {"move_money"})


def pay_flow(d, *, yes="pay", pay_in=()):
    steps(d)["lost_card"]["tools"].append("move_money")
    steps(d)["lost_card"]["on"]["confirm_move_money"] = "pay_confirm"
    steps(d)["pay_confirm"] = {"type": "confirm", "action": "move_money", "timeout_s": 60,
                               "on": {"yes": yes, "no": "lost_card", "unclear": "lost_card", "failed": "lost_card",
                                      "timeout": "lost_card"}}
    steps(d)["pay"] = {"type": "action", "action": "move_money", "timeout_s": 10,
                       "on": {"ok": "lost_card", "refused": "lost_card", "error": "lost_card"}}
    for src in pay_in:
        steps(d)[src]["on"]["timeout"] = "pay"


def test_example_flow_valid():
    assert validate(mutate()).ok


def test_unknown_agent():
    got = issues(mutate(lambda d: steps(d)["front"].update(agent="teller")))
    assert ("unknown_agent", "front") in got and ("tool_not_for_agent", "front") in got


def test_inactive_prompt_refused(tmp_path):
    got = issues(mutate(), prompts_root=tmp_path)
    assert {("agent_prompt_inactive", "front"), ("agent_prompt_inactive", "lost_card")} <= set(got)


def test_unknown_tool():  # publish mode with nothing registered; load mode (DEFAULT) accepts the name as a connector tool
    publish = replace(DEFAULT, connectors=frozenset())
    assert ("unknown_tool", "front") in issues(mutate(lambda d: steps(d)["front"]["tools"].append("wire_money")), publish)


def test_tool_for_wrong_agent():
    assert ("tool_not_for_agent", "front") in issues(mutate(lambda d: steps(d)["front"]["tools"].append("list_cards")))


def test_front_door_cannot_be_granted_request_freeze():
    def f(d):
        steps(d)["front"]["tools"].append("request_freeze")
        steps(d)["front"]["on"]["confirm_request_freeze"] = "freeze_confirm"
    got = issues(mutate(f))
    assert ("tool_not_in_policy", "front") in got  # the policy check holds even where tool_not_for_agent also fires


def test_front_door_policy_check_alone(monkeypatch):
    # the catalogue says the front door implements request_freeze; only the policy table still refuses it
    cat = Catalogue(tools=(replace(DEFAULT.tool("request_freeze"), agents=frozenset({"front_door", "lost_card"})),
                           *[t for t in DEFAULT.tools if t.name != "request_freeze"]),
                    line_ids=DEFAULT.line_ids, runnable_actions=DEFAULT.runnable_actions)
    def f(d):
        steps(d)["front"]["tools"].append("request_freeze")
        steps(d)["front"]["on"]["confirm_request_freeze"] = "freeze_confirm"
    assert [c for c in issues(mutate(f), cat) if c[1] == "front"] == [("tool_not_in_policy", "front")]


def test_state_changing_tool_without_confirm_event():
    got = issues(mutate(lambda d: steps(d)["lost_card"]["on"].pop("confirm_request_freeze")))
    assert ("confirm_missing", "lost_card") in got


def test_confirm_edge_to_wrong_step():
    got = issues(mutate(lambda d: steps(d)["lost_card"]["on"].update(confirm_request_freeze="bye")))
    assert ("confirm_target_wrong", "lost_card") in got


def test_confirm_for_other_tool():
    def f(d):
        steps(d)["freeze_confirm"]["action"] = "list_cards"
    got = issues(mutate(f))
    assert ("confirm_target_wrong", "lost_card") in got and ("confirm_target_wrong", "freeze_confirm") in got


def test_confirm_failed_edge_must_return_to_agent():
    got = issues(mutate(lambda d: steps(d)["freeze_confirm"]["on"].update(failed="bye")))
    assert got == [("confirm_not_returning", "freeze_confirm")]


def test_confirm_returning_to_agent_without_the_tool_refused():
    got = issues(mutate(lambda d: steps(d)["freeze_confirm"]["on"].update(no="front")))
    assert got == [("confirm_not_returning", "freeze_confirm")]


def test_confirm_timeout_must_return_to_a_granting_agent_or_end():
    assert issues(mutate(lambda d: steps(d)["freeze_confirm"]["on"].update(timeout="bye"))) == []  # an end step
    got = issues(mutate(lambda d: steps(d)["freeze_confirm"]["on"].update(timeout="front")))  # grants no freeze tool
    assert got == [("confirm_not_returning", "freeze_confirm")]


def test_confirm_timeout_may_not_run_the_action(money):
    def f(d):
        pay_flow(d)
        steps(d)["pay_confirm"]["on"]["timeout"] = "pay"
    assert ("confirm_not_returning", "pay_confirm") in issues(mutate(f), money)


def test_yes_must_run_an_action_of_the_confirmed_tool(money):
    def f(d):
        pay_flow(d)
        steps(d)["pay"]["action"] = "freeze_card"  # runnable, but not a call action of move_money
    assert ("confirm_not_returning", "pay_confirm") in issues(mutate(f), money)


def test_a_second_action_step_after_one_yes_is_unconfirmed(money):
    def f(d):
        pay_flow(d)
        steps(d)["pay2"] = dict(steps(d)["pay"])
        steps(d)["pay"]["on"]["ok"] = "pay2"  # one yes, two runs
    got = issues(mutate(f), money)
    assert ("action_unconfirmed", "pay2") in got and ("action_unconfirmed", "pay") not in got


def test_action_step_reached_without_confirm(money):
    got = issues(mutate(lambda d: pay_flow(d, pay_in=("front",))), money)
    assert ("action_unconfirmed", "pay") in got


def test_action_step_reached_only_via_confirm_yes_is_valid(money):
    doc = mutate(pay_flow)
    assert issues(doc, money) == []
    assert validate(doc, money).ok


def test_action_step_as_start_is_unconfirmed(money):
    assert ("action_unconfirmed", "pay") in issues(mutate(pay_flow, start="pay"), money)


def test_action_step_reached_by_confirm_no_is_unconfirmed(money):
    def f(d):
        pay_flow(d)
        steps(d)["pay_confirm"]["on"]["no"] = "pay"
    assert ("action_unconfirmed", "pay") in issues(mutate(f), money)


def test_action_not_runnable():
    def f(d):
        steps(d)["act"] = {"type": "action", "action": "confirm_freeze", "timeout_s": 10,
                           "on": {"ok": "bye", "refused": "bye", "error": "bye"}}
        steps(d)["freeze_confirm"]["on"]["yes"] = "act"
    assert ("action_not_runnable", "act") in issues(mutate(f))


def test_read_only_action_step_is_valid():
    def f(d):
        steps(d)["act"] = {"type": "action", "action": "list_cards", "timeout_s": 10,
                           "on": {"ok": "lost_card", "refused": "lost_card", "error": "lost_card"}}
        steps(d)["front"]["on"]["timeout"] = "act"
    assert issues(mutate(f)) == []


def test_handoff_target_unknown():
    assert ("handoff_target_unknown", "front") in issues(mutate(lambda d: steps(d)["front"]["on"].update(handoff_teller="bye")))


def test_handoff_to_self():
    assert ("handoff_to_self", "front") in issues(mutate(lambda d: steps(d)["front"]["on"].update(handoff_front_door="front")))


def test_handoff_target_wrong_agent():
    got = issues(mutate(lambda d: steps(d)["front"]["on"].update(handoff_lost_card="front")))
    assert got == [("handoff_target_wrong_agent", "front")]
    assert ("handoff_target_wrong_agent", "front") in issues(mutate(lambda d: steps(d)["front"]["on"].update(handoff_lost_card="bye")))


def test_unknown_line_in_say():
    def f(d):
        steps(d)["hello"] = {"type": "say", "line": "HELLO_THERE", "timeout_s": 10, "on": {"ok": "front", "timeout": "bye"}}
        steps(d)["front"]["on"]["timeout"] = "hello"
    assert ("unknown_line", "hello") in issues(mutate(f))


def test_unknown_entry_line():
    assert ("unknown_line", "front") in issues(mutate(lambda d: steps(d)["front"].update(entry_line="NOPE")))


def test_unknown_end_line():
    assert ("unknown_line", "bye") in issues(mutate(lambda d: steps(d)["bye"].update(line="NOPE")))


def test_escalate_step_validates():  # live only with ESCALATION_HUMANS=1 at run time, not at validation
    def f(d):
        steps(d)["human"] = {"type": "escalate", "queue": "general"}
        steps(d)["front"]["on"]["timeout"] = "human"
    assert not [i for i in issues(mutate(f)) if i[1] == "human"]


def test_verification_slot_refused():
    def f(d):
        steps(d)["menu"] = {"type": "collect", "slot": "verification", "prompt_line": "KEYPAD_ENTRY", "tries": 2,
                            "timeout_s": 30, "options": {"a": ["x"], "b": ["y"]},
                            "on": {"choice_a": "bye", "choice_b": "bye", "unclear": "bye", "timeout": "bye"}}
        steps(d)["front"]["on"]["timeout"] = "menu"
    assert ("kind_unsupported", "menu") in issues(mutate(f))


def test_validate_runs_structure_first_and_reports_both():
    def f(d):
        steps(d)["front"]["on"].pop("timeout")
        steps(d)["front"]["tools"].append("wire_money")
    report = validate(mutate(f), replace(DEFAULT, connectors=frozenset()))
    codes = [i.code for i in report.issues]
    assert not report.ok and codes.index("event_missing") < codes.index("unknown_tool")


def test_validate_matches_its_two_halves():
    doc = mutate(lambda d: steps(d)["front"]["tools"].append("wire_money"))
    assert list(validate(doc).issues) == validate_structure(doc) + validate_policy(doc)


def test_every_action_outside_state_changing_is_read_only():
    for tool in DEFAULT.tools:
        for action in tool.call_actions & specialists.READ_ONLY:
            assert action in {"list_cards", "get_balance", "list_transactions"}, (tool.name, action)
    assert not {f.name for f in dataclasses.fields(Tool)} & {"read_only", "state_changing"}
    assert [t.name for t in DEFAULT.tools if t.state_changing] == ["order_replacement_card", "request_freeze"]


def test_state_changing_matches_what_call_state_may_run():
    # every action the specialists may run is either state-changing or runnable read-only in the catalogue
    for name in specialists.names():
        for action in specialists.allowed_actions(name) & specialists.READ_ONLY:
            assert any(action in t.call_actions for t in DEFAULT.tools)


def test_read_only_is_an_explicit_short_list_and_everything_else_changes_state():
    assert specialists.READ_ONLY == {"list_cards", "get_balance", "list_transactions"}
    assert specialists.state_changing("move_money") and not specialists.state_changing("list_cards")
    every = set().union(*(s.actions for s in specialists.SPECIALISTS), *(t.call_actions for t in DEFAULT.tools))
    assert all(specialists.state_changing(a) for a in every - specialists.READ_ONLY)


def test_a_tool_is_read_only_only_if_every_action_it_runs_is():
    tool = lambda *acts: Tool("t", frozenset({"lost_card"}), frozenset(acts))  # noqa: E731
    assert tool("list_cards", "move_money").state_changing and tool("move_money").state_changing
    assert not tool("list_cards").state_changing and not tool().state_changing
