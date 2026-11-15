"""SYNAPSE_VOICE_AS_STRONG (demo): a voice_verified caller satisfies a strong_verified need the tier table marks overridable.
The table in specialists.MIN_TIER is the one place; the recorded tier never changes. Default off = strict tiers."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_voice_callstate import DOB, act, audit, dob, handoff, make_env, record, state, unit, voice
from test_voice_callstate import staff_file  # noqa: F401

from synapse import specialists
from synapse.callmemory import CallMemory
from synapse.memory.app import create_app as memory_app
from synapse.policy.calls import action_refusal
from synapse.specialists import MIN_TIER, SPECIALISTS, tier_ok

# what the table must say, written out independently of it: key -> (needs strong, overridable)
STRICT = {a: (True, True) for a in ("get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card",
                                    "order_card", "memory.recall", "card.last4", "handoff", "verify")}
STRICT["tool.connector_call"] = (True, True)  # tools-runtime-r2 9d1e26f1: connector tools default to strong_verified (owner config may lower); fails closed
STRICT |= {a: (True, False) for a in ("voice.enrol", "forget_me", "forget_voiceprint", "memory.forget")}
BLOCK = ("list_cards", "request_freeze", "confirm_freeze", "freeze_card")
ENTRY_AND_BANK = ("get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card", "order_card")


@pytest.fixture
def block_on(monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")


def flag(monkeypatch, on):
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", "1") if on else monkeypatch.delenv("SYNAPSE_VOICE_AS_STRONG", raising=False)


def test_the_table_holds_exactly_the_strict_defaults():
    assert {k: (v[0] == "strong_verified", v[1]) for k, v in MIN_TIER.items() if k not in BLOCK} == STRICT
    assert all(MIN_TIER[a] == ("voice_verified", True) for a in BLOCK)  # voice_verified only while the block switch is on
    lost = next(s for s in SPECIALISTS if s.name == "lost_card")
    assert lost.voice_actions == frozenset(BLOCK) and set(ENTRY_AND_BANK + BLOCK) <= lost.actions


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("key", sorted(STRICT))
def test_every_key_in_both_flag_states(monkeypatch, key, on):
    flag(monkeypatch, on)
    assert tier_ok("strong_verified", key) and not tier_ok("unverified", key)
    assert tier_ok("voice_verified", key) is (on and STRICT[key][1])  # never for a non-overridable key
    assert (specialists.admitted_by_flag("voice_verified", key) is (on and STRICT[key][1]))
    assert not specialists.admitted_by_flag("strong_verified", key)


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("block", [False, True])
@pytest.mark.parametrize("action", ENTRY_AND_BANK + BLOCK)
def test_policy_action_refusal_for_a_voice_caller(monkeypatch, action, block, on):
    flag(monkeypatch, on)
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1") if block else monkeypatch.delenv("SYNAPSE_VOICE_ENROL", raising=False)
    refused = action_refusal(CallMemory(active="lost_card", tier="voice_verified"), action)
    assert (refused is None) is (on or (block and action in BLOCK)), action
    assert action_refusal(CallMemory(active="lost_card", tier="strong_verified"), action) is None


class FakeCallState:
    def get_state(self, call_id, token, caller_sid=""):
        return {"state": "verified", "customer_id": "C1001", "tier": "voice_verified",
                **({"voice_as_strong": True} if specialists.voice_as_strong() else {})}  # as call-state answers with its own flag on


@pytest.mark.parametrize("on", [False, True])
def test_memory_recall_gate_in_both_flag_states(tmp_path, monkeypatch, on):
    flag(monkeypatch, on)
    c = TestClient(memory_app(FakeCallState(), str(tmp_path / "m.db")))
    r = c.get("/calls/a/memory", headers={"Authorization": "Bearer tok-a"})
    assert r.status_code == (200 if on else 403)
    # forget needs the real strong tier: the flag never lifts it
    assert c.delete("/calls/a/memory", headers={"Authorization": "Bearer tok-a"}).status_code == 403


@pytest.mark.parametrize("on", [False, True])
def test_memory_forget_needs_strong_verified(tmp_path, monkeypatch, on):
    flag(monkeypatch, on)

    class Strong(FakeCallState):
        def get_state(self, *a, **k):
            return {**super().get_state(*a, **k), "tier": "strong_verified"}
    c = TestClient(memory_app(Strong(), str(tmp_path / "m.db")))
    assert c.delete("/calls/a/memory", headers={"Authorization": "Bearer tok-a"}).status_code == 200


@pytest.mark.parametrize("on", [False, True])
def test_callstate_admits_a_voice_caller_to_strong_actions_and_audits_it(tmp_path, monkeypatch, block_on, on):
    flag(monkeypatch, on)
    env = make_env(tmp_path)
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    assert handoff(env, "lost_card").status_code == 200  # the block switch lets a voice match into the step either way
    env.c.post(f"/calls/{env.id}/joined", json={"agent": "lost_card"}, headers=env.auth)
    assert act(env, "get_balance").status_code == (200 if on else 403)
    assert (act(env, "request_order_card", "card-1").status_code == 403) is not on
    assert act(env, "list_cards").status_code == 200
    rows = {r["action"]: r for r in audit(env) if r["outcome"] == "allowed"}
    assert ("admitted_by" in rows.get("get_balance", {})) is on and (not on or rows["get_balance"]["admitted_by"] == "voice_only")
    assert "admitted_by" not in rows["list_cards"]  # the block step needs only voice: not admitted by the flag
    assert state(env)["tier"] == record(env)["tier"] == "voice_verified"  # the model stays two tiers either way


@pytest.mark.parametrize("on", [False, True])
def test_enrol_forget_and_voiceprint_delete_judge_the_real_tier(tmp_path, monkeypatch, block_on, on):
    flag(monkeypatch, on)
    env = make_env(tmp_path)
    voice(env, "C1001", unit(0))
    body = {"consent": True, "embeddings": [unit(0).tolist()] * 3}
    for r in (env.c.post(f"/calls/{env.id}/voice/enrol", json=body, headers=env.auth),
              env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth),
              env.c.post(f"/calls/{env.id}/forget", headers=env.auth)):
        assert r.status_code == 403, r.request.url
    assert dob(env, DOB).status_code == 200  # the real strong tier opens them
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth).status_code == 200


@pytest.mark.parametrize("on", [False, True])
def test_the_spoken_line_after_a_voice_match(monkeypatch, on):
    from synapse.workers import lines
    flag(monkeypatch, on)
    assert lines.voice_ok() == ("We have confirmed it is you." if on else "Thanks, you're verified.")


def test_no_check_outside_the_table_asks_for_strong_verified_by_hand():
    root = Path(specialists.__file__).parent
    bad = [f"{p.relative_to(root)}:{i}" for p in root.rglob("*.py") if p.name != "specialists.py"
           for i, line in enumerate(p.read_text().splitlines(), 1) if re.search(r'meets_tier\([^)]*"strong_verified"', line)]
    assert bad == []
