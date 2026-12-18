"""Verify first, then hand off. A caller asking for a team their tier does not reach yet is normal: the first transfer is
answered "verify first" by the worker and call-state's handoff is not asked, but the worker reports the refusal, so the
supervisor's Refused attempts panel (read from call-state's audit file) shows it (owner decision 2026-12-06). A model that
transfers again without verifying is refused and recorded by call-state.
Run with no flow engine, the direct engine and the LangGraph engine."""
import shutil
from pathlib import Path

import pytest
from fake_llm import call, say
from flow_registry_fixtures import head_flows
from session_harness import harness

from synapse.callstate.refusals import read_call_refusals
from synapse.flow import lines as flow_lines
from synapse.workers import lines
from synapse.studio.load_agent import load_agent

KINDS = ("none", "direct", "langgraph")


@pytest.fixture(autouse=True)
def targets():
    load_agent("lost_card")  # a call pins the whole team; the harness's start agent registers only itself
    load_agent("products_loans")


def live_main_line(tmp_path) -> Path:
    """flows/ with `main` bound to main_line@v004, the live binding: its front step has verify_caller (v001 has not)."""
    root = tmp_path / "flows"
    shutil.copytree(head_flows(), root)
    flow_lines.bind("main", "main_line", "v004", number=None, label="Main line", exposure="public", approval=None,
                    actor="tester", channel="shell", root=root)
    return root


def make(tmp_path, monkeypatch, kind, **kw):
    if kind == "langgraph":
        pytest.importorskip("langgraph")
    if kind != "none":
        monkeypatch.setenv("FLOW_ENGINE", kind)
    return harness(tmp_path, engine=kind != "none", flows_root=live_main_line(tmp_path), **kw)


def refused(h) -> list[dict]:
    """What the Refused attempts panel shows for this call."""
    return read_call_refusals(h.audit_path, h.call_id)["items"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_normal_call_routes_after_verifying_and_shows_the_verify_first_refusal(tmp_path, monkeypatch, kind):
    h = make(tmp_path, monkeypatch, kind, responses=[
        call("I lost my card", "transfer", target="lost_card"),
        say(lines.verify_first("lost_card"), "Please enter your details on the keypad."),
        call("done", "transfer", target="lost_card"),
        say(lines.CONTINUE, "I can help with your card.")])
    h.run("I lost my card")
    assert lines.verify_first("lost_card") in h.tool_outputs()
    assert h.session.current_agent.label == "front_door"
    h.verify()  # the keypad
    h.run("done")
    assert h.session.current_agent.label == "lost_card"
    assert [r["action"] for r in refused(h)] == ["handoff"]
    assert [(r["outcome"], r["reason"]) for r in h.audit() if r.get("action") == "handoff"] == [("refused", "verify first"), ("allowed", "lost_card")]


@pytest.mark.parametrize("kind", KINDS)
def test_a_repeat_transfer_without_verifying_is_refused_and_recorded(tmp_path, monkeypatch, kind):
    hint = lines.verify_first("lost_card")
    h = make(tmp_path, monkeypatch, kind, responses=[
        call("I lost my card", "transfer", target="lost_card"),
        call(hint, "transfer", target="lost_card"),  # told to verify, transfers again
        say(hint, "Please enter your details on the keypad.")])
    h.run("I lost my card")
    assert h.session.current_agent.label == "front_door"
    rows = [r for r in h.audit() if r.get("action") == "handoff"]
    assert [(r["outcome"], r["reason"]) for r in rows] == [("refused", "verify first"), ("refused", "tier too low: needs strong_verified")]
    assert [r["action"] for r in refused(h)] == ["handoff", "handoff"]


def test_a_specialist_is_told_to_go_back_to_the_front_door_with_a_refused_attempt(tmp_path):
    from test_knowledge_agents import ISA, kharness
    h = kharness(tmp_path, knowledge={"my card is gone": ISA}, start=load_agent("general_help"), active="general_help", responses=[
        call("my card is gone", "transfer", target="lost_card"),
        say(lines.verify_via_front_door(), "Let me take you back to the main menu first.")])
    h.run("my card is gone")
    h.settle()  # the refusal report goes in the background: the turn never waits on it
    assert lines.verify_via_front_door() in h.tool_outputs()
    assert [r["action"] for r in refused(h)] == ["handoff"]


def test_the_verify_first_report_never_holds_the_transfer_turn():
    import asyncio
    from types import SimpleNamespace
    from synapse.workers.base import SynapseAgent
    soon = []

    class Client:
        async def get_record(self):
            return {"tier": "unverified"}

        async def refused_locked(self, code="call_locked"):  # call-state slow to answer
            await asyncio.Event().wait()

        def refused_soon(self, code):
            soon.append(code)
    me, deps = SimpleNamespace(_verify_told=set()), SimpleNamespace(client=Client(), call_id="c1")
    async def go():
        return await asyncio.wait_for(SynapseAgent._verify_before(me, deps, "lost_card", asyncio.ensure_future(deps.client.get_record())), 1.0)
    assert asyncio.run(go()) is True
    assert soon == ["verify_first"]


def test_a_team_the_tier_reaches_goes_straight_to_call_state(tmp_path):
    h = harness(tmp_path, responses=[call("a loan please", "transfer", target="products_loans"),
                                     say(lines.CONTINUE, "Happy to help with loans.")])
    h.run("a loan please")
    assert h.session.current_agent.label == "products_loans" and refused(h) == []
