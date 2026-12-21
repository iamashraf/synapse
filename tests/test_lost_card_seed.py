"""lost_card is a definition, not a class: same tools, same call-state actions and tiers as the built-in had, and connector
tools only where both its definition and the step list them."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
import seeded
from fake_llm import call
from session_harness import harness, lost_card_harness

from synapse import tiers
from synapse.callstate.studiopin import pin_agents
from synapse.policy.agent_view import AgentView
from synapse.studio.load_agent import load_agent
from synapse.workers import connector_tools, lines, pinned
from synapse.workers.defined_agent import DefinedAgent

# what the built-in's registry row said
ACTIONS = {"list_cards", "request_freeze", "confirm_freeze", "freeze_card", "get_balance", "list_transactions",
           "request_dispute", "confirm_dispute", "open_dispute", "request_order_card", "confirm_order_card", "order_card"}


def _pin():
    aset = seeded.activeset()
    lock = aset.agents["lost_card"][0]
    return pin_agents({"agent:lost_card": {"version": lock.version, "sha256": lock.sha256}}, aset)["lost_card"]


def test_the_seed_is_the_only_definition_of_lost_card():
    agent = load_agent("lost_card")()
    assert isinstance(agent, DefinedAgent) and agent.label == "lost_card"
    assert {t.id for t in agent.tools} >= {"list_cards", "request_freeze", "recall_memory", "order_replacement_card",
                                           "check_balance", "list_transactions", "open_dispute", "transfer", "end_call"}


@pytest.mark.parametrize("voice", ["", "1"])
def test_call_state_allows_the_same_actions_at_the_same_tiers_as_the_built_in(monkeypatch, voice):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", voice)
    view = AgentView({"lost_card": _pin()})
    assert view.allowed_actions("lost_card") == ACTIONS
    assert view.entry_tier("lost_card") == ("voice_verified" if voice else "strong_verified")
    assert {a: view.action_tier("lost_card", a) for a in ACTIONS} == {a: tiers.min_tier(a) for a in ACTIONS}


@pytest.mark.parametrize("granted, step, offered", [
    (("lookup_crm",), ("lookup_crm",), True), ((), ("lookup_crm",), False), (("lookup_crm",), (), False)])
def test_a_connector_tool_is_offered_only_when_the_agent_grants_it_and_the_step_lists_it(monkeypatch, granted, step, offered):
    class Tool:
        id = "lookup_crm"

    monkeypatch.setattr(connector_tools, "offered", lambda rt, call_id: [Tool()])
    base = load_agent("lost_card")
    agent = DefinedAgent(replace(base.args[0], connectors=granted), step=SimpleNamespace(tools=step, on=(), goal=""))
    seen = []

    async def update(tools):
        seen.extend(t.id for t in tools)

    agent.update_tools = update
    monkeypatch.setattr(DefinedAgent, "session", SimpleNamespace(userdata=SimpleNamespace(evidence=SimpleNamespace())))  # gets the prefix hash
    asyncio.run(agent._offer_connector_tools("c1"))
    assert ("lookup_crm" in seen) is offered


def test_the_pin_carries_the_connector_grants():
    aset = seeded.activeset()
    lock, defn = aset.agents["lost_card"]
    defn = defn.model_copy(update={"connectors": ["lookup_crm"]})
    got = pin_agents({"agent:lost_card": {"version": lock.version, "sha256": lock.sha256}},
                     replace(aset, agents={"lost_card": (lock, defn)}))
    from synapse.workers.pinned import build
    assert build("lost_card", got["lost_card"]).connectors == ("lookup_crm",)


def test_the_seed_holds_every_eval_item():
    items = seeded.activeset().agents["lost_card"][1].scenarios
    assert len(items) == 14 and len({s.id for s in items}) == 14


@pytest.mark.parametrize("answer, card", [("Yes please", "frozen"), ("No", "active")])
def test_the_freeze_is_read_back_by_code_and_runs_only_on_a_yes(tmp_path, answer, card):
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    assert h.assistant_texts()[-1] == lines.readback("debit", "1111") and h.card("card-1") == "active"
    h.run(answer)
    assert h.card("card-1") == card
    assert [a["outcome"] for a in h.audit() if a["action"] == "freeze_card"] == (["allowed"] if card == "frozen" else [])


@pytest.mark.parametrize("voice, enters", [("1", True), ("", False)])
def test_a_voice_match_enters_lost_card_only_while_the_voice_block_is_on(tmp_path, monkeypatch, voice, enters):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", voice)
    monkeypatch.setattr(pinned, "_built", {})  # one job per process: the worker keeps a pin's tier for its sha
    h = harness(tmp_path, verified=True, responses=[call("lost my card", "transfer", target="lost_card")], stop_at_handoff=True)
    h.app.state.calls[h.call_id]["record"].tier = "voice_verified"
    h.run("lost my card")
    assert (("handoff", "allowed") in [(a["action"], a["outcome"]) for a in h.audit()]) is enters
