"""The committed flow data (flows/) and the conformance of the catalogue to the code as built. A new tool, line or
agent has to be added to both the catalogue and the code, or one of these fails."""
import asyncio
import json
import math
import re
from pathlib import Path

from flow_fixtures import EXAMPLE
from livekit.agents import llm
from synapse import specialists
from synapse.flow import gate, lines, loader, simulate, store
from synapse.flow.catalogue import DEFAULT
from synapse.flow.model import AgentStep, ConfirmStep
from synapse.workers import confirm
from synapse.workers import lines as worker_lines
from synapse.workers.base import resolve
from synapse.workers.common import CallStateClient
from synapse.workers.front_door import FrontDoor
from synapse.workers.lost_card import LostCard

FLOWS = Path(__file__).resolve().parents[1] / "flows"
AGENT_CLASSES = {"front_door": FrontDoor, "lost_card": LostCard}


def committed_doc():
    return store.read("lost_card_line", "v001", FLOWS)


# ---- the data ------------------------------------------------------------------------------------------------

def test_registry_loads_and_flow_is_active():
    reg = store.load_registry(FLOWS)
    assert {k: v.state for k, v in reg.flows["lost_card_line"].versions.items()} == {"v001": "active"}
    assert FLOWS == store.FLOWS_ROOT


def test_the_committed_file_is_the_documented_flow():
    assert loader.sha256(committed_doc()) == loader.sha256(loader.load_text(EXAMPLE, fmt="yaml"))


def test_default_line_resolves_to_lost_card_line_v001():
    got = lines.resolve_line(None, root=FLOWS)
    assert (got.line, got.flow, got.version) == ("main", "lost_card_line", "v001")
    assert got.sha256 == loader.sha256(got.doc)
    [line] = lines.list_lines(FLOWS)
    assert (line["id"], line["label"], line["exposure"], line["number"]) == ("main", "Main line", "public", None)


def test_audit_chain_verifies():
    assert store.verify_audit(FLOWS) == store.audit_head(FLOWS)
    rows = store.audit_rows(FLOWS)
    assert [r["action"] for r in rows] == ["add_candidate", "publish", "bind"]
    assert {r["channel"] for r in rows} == {"shell"}
    assert not any(re.search(r"/Users/|/home/|\w@\w+\.\w", json.dumps(r)) for r in rows)  # no home path or address committed


def test_gate_passes_on_committed_data():
    result = gate.run("lost_card_line", "v001", root=FLOWS)
    assert result.ok, result.issues
    assert result.walk.edges == result.walk.edges_covered


def test_every_edge_of_the_flow_has_a_witness_path():
    walked = simulate.walk(committed_doc(), DEFAULT)
    assert walked.issues == [] and walked.edges == walked.edges_covered == 12


# ---- the catalogue against the code --------------------------------------------------------------------------

def tool_names(cls) -> set[str]:
    return {t.info.name for t in llm.find_function_tools(cls)} - {"transfer"}


def test_catalogue_tools_equal_agent_tools():
    doc = committed_doc()
    for agent, cls in AGENT_CLASSES.items():
        in_catalogue = {t.name for t in DEFAULT.tools if agent in t.agents}
        granted = {t for s in doc.steps.values() if isinstance(s, AgentStep) and s.agent == agent for t in s.tools}
        assert tool_names(cls) == in_catalogue == granted, agent


def test_handoffs_equal_specialist_registry():
    doc = committed_doc()
    front = next(s for s in doc.steps.values() if isinstance(s, AgentStep) and s.agent == specialists.FRONT_DOOR)
    assert {e.removeprefix("handoff_") for e in front.on if e.startswith("handoff_")} == specialists.names()
    for name in specialists.names():  # every specialist hands back to the front door, and its class is the registry's
        step = next(s for s in doc.steps.values() if isinstance(s, AgentStep) and s.agent == name)
        assert f"handoff_{specialists.FRONT_DOOR}" in step.on
        assert AGENT_CLASSES[name] is resolve(name)


def test_every_catalogue_line_id_resolves_in_lines_module():
    for line_id in DEFAULT.line_ids:
        assert isinstance(getattr(worker_lines, line_id, None), str), line_id
    doc = committed_doc()
    used = {getattr(s, k) for s in doc.steps.values() for k in ("line", "entry_line", "prompt_line") if getattr(s, k, None)}
    assert used == {"GREETING"} and used <= DEFAULT.line_ids


def test_catalogue_call_actions_equal_policy():
    for agent in (specialists.FRONT_DOOR, *specialists.names()):
        from_tools = frozenset().union(*(t.call_actions for t in DEFAULT.tools if agent in t.agents))
        assert from_tools == specialists.allowed_actions(agent), agent


def test_state_changing_set_matches_catalogue():
    from_catalogue = frozenset().union(*(t.call_actions for t in DEFAULT.tools if t.state_changing))
    assert from_catalogue == specialists.STATE_CHANGING
    assert {t.name for t in DEFAULT.tools if t.state_changing} == {"request_freeze"}
    assert DEFAULT.runnable_actions <= frozenset().union(*(t.call_actions for t in DEFAULT.tools))


def test_the_flow_grants_no_action_that_policy_would_refuse_to_its_agent():
    for step in committed_doc().steps.values():
        if isinstance(step, AgentStep):
            for tool in step.tools:
                for action in DEFAULT.tool(tool).call_actions:
                    assert action in specialists.allowed_actions(step.agent), (step.agent, action)


def test_hop_limit_not_in_document():
    assert "hop" not in loader.canonical(committed_doc()).decode().lower()  # call-state's HANDOFF_HOP_LIMIT, not the flow's


def test_timeout_equals_call_max_seconds_default():
    source = (Path(__file__).resolve().parents[1] / "synapse" / "callstate" / "app.py").read_text()
    default = float(re.search(r'env_setting\("CALL_MAX_SECONDS",\s*"(\d+)"', source).group(1))
    agents = [s for s in committed_doc().steps.values() if isinstance(s, AgentStep)]
    assert agents and {s.timeout_s for s in agents} == {default} == {1800}


def test_confirm_timeout_covers_worst_case_task():
    client = CallStateClient("call", "token", agent="lost_card")
    request_timeout = client._http.timeout.read
    asyncio.run(client.aclose())
    # the longest read-back: slow speech is taken as 2 words a second
    longest = max(worker_lines.readback(kind, "0000") for kind in worker_lines.CARD_KINDS)
    spoken = math.ceil(len(longest.split()) / 2.0)
    worst = spoken + 2 * (confirm.WAIT_SECONDS + confirm.HOLD_MAX) + request_timeout
    [step] = [s for s in committed_doc().steps.values() if isinstance(s, ConfirmStep)]
    assert step.timeout_s >= worst, (step.timeout_s, worst)
