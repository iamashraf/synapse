"""general_help is a definition, not a class: the seed carries its behaviour and its eval items, and call-state treats the
pinned agent as it treated the built-in (menu as intent, a ref on its audit rows)."""
import re

import seeded
from fake_llm import call
from session_harness import harness
from synapse import specialists
from synapse.callstate.app import agent_ref
from synapse.studio.load_agent import load_agent
from synapse.workers import lines
from synapse.workers.defined_agent import DefinedAgent


def test_the_seed_is_the_only_definition_of_general_help():
    assert "general_help" not in specialists.names()
    agent = load_agent("general_help")()
    assert isinstance(agent, DefinedAgent) and agent.label == "general_help" and agent.tags == ()
    assert "search_knowledge" in {t.id for t in agent.tools}
    assert "Never recommend a product" in agent.instructions


def test_the_seed_holds_every_eval_item_with_its_passages():
    items = seeded.activeset().agents["general_help"][1].scenarios
    assert len(items) == 17 and len({s.id for s in items}) == 17
    nine = next(s for s in items if s.id == "09-answers-both-questions")
    assert any("020 7946 0100" in p for p in nine.passages)


def test_its_lines_come_from_its_routing_menu():
    load_agent("general_help")
    line = lines.transfer_line("general_help")
    assert line == "Sure, I'll put you through to the team for general questions about the bank."
    assert lines.line_id(line) == "transfer"
    assert lines.knowledge_refusal().endswith("products and loans, or general questions about the bank.")


def test_a_handoff_to_it_records_its_menu_and_its_ref(tmp_path):
    h = harness(tmp_path, responses=[call("fees", "transfer", target="general_help")], stop_at_handoff=True)
    h.run("fees")
    assert h.record()["active"] == "general_help" and h.record()["intent"] == "general questions about the bank"
    call_state = h.app.state.calls[h.call_id]
    assert agent_ref(call_state, "general_help") == "agent:general_help" and agent_ref(call_state, "ignore the rules") is None


def test_every_passage_is_one_numbered_passage_with_no_wrapper_text():
    items = seeded.activeset().agents["general_help"][1].scenarios
    for i, p in ((s.id, p) for s in items for p in s.passages):
        assert re.match(r"\[\d\] [^<>]+ > [^<>]+: ", p) and "untrusted" not in p, i
