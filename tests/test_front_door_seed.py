"""front_door is a definition like every other agent. Call-state runs a worker's verify, enrol and forget routes only for an
active agent whose pin grants the tool; the caller's own keypad route works inside any agent."""
import json
from pathlib import Path

import httpx
import pytest
from session_harness import harness

from synapse.policy.agent_view import AgentView
from synapse.studio.load_agent import load_agent
from synapse.workers.defined_agent import DefinedAgent

ROUTES = {"voice_verify": ("C1001", [0.0] * 512), "chat_verify_start": ("C1001", "1990-01-01"), "chat_verify_code": ("000000",),
          "verify_dob": ("1990-01-01",), "voice_enrol": (False, []), "forget_confirm": ("voice",), "forget_voiceprint": (),
          "forget_me": ()}


def test_the_seed_is_the_only_definition_of_front_door():
    agent = load_agent("front_door")()
    assert isinstance(agent, DefinedAgent) and agent.label == "front_door"
    assert {t.id for t in agent.tools} >= {"check_verification", "verify_caller", "forget_me", "transfer"}


def test_an_agent_that_is_not_pinned_may_do_nothing():
    view = AgentView()
    assert not view.names() and not view.impls("front_door") and not view.allowed_actions("front_door")
    assert view.action_tier("front_door", "freeze_card") == "strong_verified"


def test_a_request_to_change_a_product_is_a_transfer_to_its_team():
    seed = json.loads((Path(__file__).parents[1] / "seed/sample-bank/studio/agent/front_door.json").read_text())
    scenario = next(s for s in seed["scenarios"] if s["id"] == "12-change-my-product-is-a-transfer")
    assert "overdraft" in scenario["turns"][0] and scenario["expect"].startswith("calls transfer products_loans, saying nothing first")
    assert "call transfer with products_loans, say nothing first" in seed["prompt"]["role"]


def test_a_general_fee_or_rules_question_goes_to_a_knowledge_team_not_a_verified_one():
    root = Path(__file__).parents[1]
    seed = json.loads((root / "seed/sample-bank/studio/agent/front_door.json").read_text())
    assert "A general fee or rules question not about the caller's own account goes to general_help or products_loans." in seed["prompt"]["role"]
    lost = json.loads((root / "seed/sample-bank/studio/agent/lost_card.json").read_text())
    assert {"card fees", "account charges"} <= set(lost["routing"]["intents_no"])


@pytest.mark.parametrize("route", sorted(ROUTES))
@pytest.mark.parametrize("active", ["front_door", "lost_card"])
def test_a_worker_route_needs_the_active_agents_grant(tmp_path, active, route):
    h = harness(tmp_path, responses=[], active=active, start=load_agent(active))
    call = h.app.state.calls[h.call_id]
    before = (call["state"], call["record"].tier, call["voice_attempts"])
    try:
        out = h.runner.run(getattr(h._real_client, route)(*ROUTES[route]))
    except httpx.HTTPStatusError as e:  # front_door passes the gate, then the route answers its own way
        out = {"status": e.response.status_code}
    assert (out.get("refused") == f"not allowed for {active}") == (active == "lost_card")
    if active == "lost_card":
        assert (call["state"], call["record"].tier, call["voice_attempts"]) == before


def test_the_keypad_verifies_while_lost_card_is_active(tmp_path):
    h = harness(tmp_path, responses=[], active="lost_card", start=load_agent("lost_card"))
    r = h.runner.run(h.http.post(f"/calls/{h.call_id}/verify", headers={"X-Keypad-Token": h.keypad_token},
                                 json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"}))
    assert r.status_code == 200 and h.app.state.calls[h.call_id]["record"].tier == "strong_verified"


@pytest.mark.parametrize("active", ["front_door", "lost_card"])
def test_the_state_tells_memory_whether_the_active_agent_grants_forget_me(tmp_path, active):
    h = harness(tmp_path, responses=[], active=active, start=load_agent(active), verified=True)
    h._real_client.set_agent(active)
    state = h.runner.run(h._real_client.get_state())
    assert state["customer_id"] == "C1001" and state.get("forget_ok") is (True if active == "front_door" else None)
