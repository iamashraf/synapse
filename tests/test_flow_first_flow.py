"""The committed flow data (flows/) and the conformance of the catalogue to the code as built. A new tool, line or
agent has to be added to both the catalogue and the code, or one of these fails."""
import asyncio
import json
import math
import re
from pathlib import Path

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import head_flows
import seeded
from synapse import entry_agent
from synapse.studio import catalogue
from synapse.flow import gate, lines, loader, simulate, store
from synapse.flow.catalogue import DEFAULT
from synapse.flow.model import AgentStep, ConfirmStep
from synapse.workers import confirm
from synapse.workers import lines as worker_lines
from synapse.workers.base import resolve
from synapse.workers.common import CallStateClient
from seed_agents import FrontDoor
from synapse.studio.load_agent import load_agent
from session_harness import LostCard
from seeded import CATALOGUE

FLOWS = head_flows()
AGENT_CLASSES = {"front_door": FrontDoor, "lost_card": LostCard}


def committed_doc(version="v002"):
    return store.read("lost_card_line", version, FLOWS)



def test_registry_loads_and_flow_is_active():
    reg = store.load_registry(FLOWS)
    assert {k: v.state for k, v in reg.flows["lost_card_line"].versions.items()} == {"v001": "retired", "v002": "retired", "v005": "active"}
    assert store.FLOWS_ROOT == Path(store.__file__).resolve().parents[2] / "flows"


def test_the_committed_file_is_the_documented_flow():
    assert loader.sha256(committed_doc("v001")) == loader.sha256(loader.load_text(EXAMPLE, fmt="yaml"))


def test_default_line_resolves_to_lost_card_line_v001():
    got = lines.resolve_line(None, root=FLOWS)
    assert (got.line, got.flow, got.version) == ("main", "main_line", "v005")
    assert got.sha256 == loader.sha256(got.doc)
    line = next(l for l in lines.list_lines(FLOWS) if l["id"] == "main")
    assert (line["id"], line["label"], line["exposure"], line["number"]) == ("main", "Main line", "public", "+15550100001")


def test_audit_chain_verifies():
    assert store.verify_audit(FLOWS) == store.audit_head(FLOWS)
    rows = store.audit_rows(FLOWS)
    assert [r["action"] for r in rows] == (["add_candidate", "publish", "bind", "add_candidate", "publish", "bind", "rebind",
                                          "add_candidate", "publish", "bind",
                                          "add_candidate", "publish", "bind",
                                          "add_candidate", "add_candidate",
                                          "add_candidate", "publish", "bind",
                                          "add_candidate", "publish", "bind",
                                          "publish", "publish", "bind", "bind", "bind",
                                          "add_candidate", "publish", "bind",
                                          "add_candidate",
                                          "bind", "bind", "bind", "bind", "bind",
                                          "add_candidate", "publish", "add_candidate", "publish", "add_candidate", "publish",
                                          "publish"] + ["bind"] * 10
                                         + ["add_candidate", "publish"] * 3 + ["rebind", "rebind", "bind", "bind"]  # the person edge on every line, demo lines
                                         + ["add_candidate", "publish", "rebind", "rebind"] + ["add_candidate", "publish", "rebind"] * 4)
    assert {r["channel"] for r in rows} == {"shell"}
    assert not any(re.search(r"/Users/|/home/|\w@\w+\.\w", json.dumps(r)) for r in rows)


def test_gate_passes_on_committed_data():
    for version in ("v001", "v002"):
        result = gate.run("lost_card_line", version, CATALOGUE, root=FLOWS)
        assert result.ok, (version, result.issues)
        assert result.walk.edges == result.walk.edges_covered


def test_every_edge_of_the_flow_has_a_witness_path():
    for version, edges in (("v001", 12), ("v002", 15)):
        walked = simulate.walk(committed_doc(version), DEFAULT)
        assert walked.issues == [] and walked.edges == walked.edges_covered == edges



AGENT_CLASSES |= {"products_loans": load_agent("products_loans"), "general_help": load_agent("general_help")}


def tool_names(cls) -> set[str]:
    return set(cls().granted())


def test_catalogue_tools_equal_agent_tools():
    doc = store.read("main_line", "v004", FLOWS)
    for agent, cls in AGENT_CLASSES.items():
        in_catalogue = {t.name for t in CATALOGUE.tools if agent in t.agents}
        granted = {t for s in doc.steps.values() if isinstance(s, AgentStep) and s.agent == agent for t in s.tools}
        assert tool_names(cls) == in_catalogue == granted | ({"open_dispute"} if agent == "lost_card" else set()), agent  # main_line grants no dispute


def test_handoffs_equal_the_seed_definitions():
    doc = store.read("main_line", "v004", FLOWS)
    front = next(s for s in doc.steps.values() if isinstance(s, AgentStep) and s.agent == entry_agent.FRONT_DOOR)
    teams = {e.removeprefix("handoff_") for e in front.on if e.startswith("handoff_")}
    assert teams == {"lost_card", "products_loans", "general_help"}
    for name in teams:
        step = next(s for s in doc.steps.values() if isinstance(s, AgentStep) and s.agent == name)
        assert f"handoff_{entry_agent.FRONT_DOOR}" in step.on


def test_every_catalogue_line_id_resolves_in_lines_module():
    for line_id in DEFAULT.line_ids:
        assert isinstance(getattr(worker_lines, line_id, None), str), line_id
    doc = committed_doc("v001")
    used = {getattr(s, k) for s in doc.steps.values() for k in ("line", "entry_line", "prompt_line") if getattr(s, k, None)}
    assert used == {"GREETING"} and used <= DEFAULT.line_ids
    edge = {line for s in committed_doc().steps.values() for line in s.lines.values()}
    assert edge <= DEFAULT.line_ids | {b.id for b in DEFAULT.built}
    for line_id in edge - DEFAULT.line_ids:
        assert callable(getattr(worker_lines, DEFAULT.built_line(line_id).builder))


def test_catalogue_call_actions_equal_policy():
    view = seeded.lost_card_view()
    for agent in (entry_agent.FRONT_DOOR, "lost_card"):
        from_tools = frozenset().union(*(t.call_actions for t in CATALOGUE.tools if agent in t.agents))
        assert from_tools == view.allowed_actions(agent), agent


def test_state_changing_set_matches_catalogue():
    every = frozenset().union(*(t.call_actions for t in DEFAULT.tools))
    assert every - catalogue.READ_ONLY == {"request_freeze", "confirm_freeze", "freeze_card",
                                                    "request_order_card", "confirm_order_card", "order_card",
                                                    "request_dispute", "confirm_dispute", "open_dispute"}
    assert {t.name for t in DEFAULT.tools if t.state_changing} == {"request_freeze", "order_replacement_card", "open_dispute"}
    assert DEFAULT.runnable_actions <= frozenset().union(*(t.call_actions for t in DEFAULT.tools))


def test_the_flow_grants_no_action_that_policy_would_refuse_to_its_agent():
    for step in committed_doc().steps.values():
        if isinstance(step, AgentStep):
            for tool in step.tools:
                for action in DEFAULT.tool(tool).call_actions:
                    assert action in seeded.lost_card_view().allowed_actions(step.agent), (step.agent, action)


def test_hop_limit_not_in_document():
    assert "hop" not in loader.canonical(committed_doc()).decode().lower()


def test_timeout_equals_call_max_seconds_default():
    source = (Path(__file__).resolve().parents[1] / "synapse" / "callstate" / "app.py").read_text()
    default = float(re.search(r'env_setting\("CALL_MAX_SECONDS",\s*"(\d+)"', source).group(1))
    agents = [s for s in committed_doc().steps.values() if isinstance(s, AgentStep)]
    assert agents and {s.timeout_s for s in agents} == {default} == {1800}


def test_confirm_timeout_covers_worst_case_task():
    client = CallStateClient("call", "token", agent="lost_card")
    request_timeout = client._http.timeout.read
    asyncio.run(client.aclose())
    longest = max(worker_lines.readback(kind, "0000") for kind in worker_lines.CARD_KINDS)
    spoken = math.ceil(len(longest.split()) / 2.0)
    worst = spoken + 2 * (confirm.WAIT_SECONDS + confirm.HOLD_MAX) + request_timeout
    [step] = [s for s in committed_doc().steps.values() if isinstance(s, ConfirmStep)]
    assert step.timeout_s >= worst, (step.timeout_s, worst)



def test_v002_steps_and_edges():
    doc = committed_doc()
    assert list(doc.steps) == ["front", "lost_card", "freeze_confirm", "freeze", "bye"]
    assert doc.steps["freeze_confirm"].on["yes"] == "freeze"
    assert doc.steps["freeze"].action == "freeze_card"
    assert doc.steps["freeze"].on == {"ok": "lost_card", "refused": "lost_card", "error": "lost_card"}
    assert doc.steps["freeze"].lines == {"ok": "FROZEN_LINE", "refused": "FREEZE_FAILED", "error": "FREEZE_UNKNOWN"}
    assert doc.steps["freeze_confirm"].lines == {"no": "FREEZE_NOT_CONFIRMED", "unclear": "FREEZE_NOT_CONFIRMED",
                                                 "failed": "FREEZE_FAILED", "timeout": "FREEZE_NOT_CONFIRMED"}
    assert doc.steps["lost_card"].lines == {"handoff_front_door": "BACK_AT_MENU", "confirm_request_freeze": "READBACK"}
    assert doc.steps["front"].lines == {"handoff_lost_card": "TRANSFER_LINE"}


def test_v002_edge_line_ids_resolve_to_today_texts():
    doc = committed_doc()
    for step in doc.steps.values():
        for line in step.lines.values():
            if line in DEFAULT.line_ids:
                assert isinstance(getattr(worker_lines, line), str)
    assert doc.steps["freeze_confirm"].lines["no"] == "FREEZE_NOT_CONFIRMED"
    assert doc.steps["freeze_confirm"].lines["failed"] == "FREEZE_FAILED"


def test_v002_max_turns_is_the_models_maximum_and_described_as_a_new_cap():
    doc = committed_doc()
    assert {s.max_turns for s in doc.steps.values() if isinstance(s, AgentStep)} == {500}
    assert "max_turns 500 is a new cap" in doc.description


def test_v001_stays_servable_and_unchanged():
    assert store.read("lost_card_line", "v001", FLOWS).steps["freeze_confirm"].on["yes"] == "lost_card"


def test_v005_lets_the_lost_card_step_order_a_replacement_after_the_freeze():
    from synapse.flow.validate import validate
    doc = loader.load_text((FLOWS / "lost_card_line" / "v005.yaml").read_text(), fmt="yaml")
    assert validate(doc, CATALOGUE).ok
    step = doc.steps["lost_card"]
    assert {"request_freeze", "order_replacement_card"} <= set(step.tools)
    assert doc.steps[step.on["confirm_order_replacement_card"]].action == "order_replacement_card"
    assert doc.steps["freeze_confirm"].on["yes"] == "freeze" and doc.steps["order_confirm"].on["yes"] == "lost_card"
