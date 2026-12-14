"""7e ruling (spec C2/R1): with voice enrolment on, an enrolled voice match is enough for the lost-card BLOCK step only
(entry to lost_card, list_cards, request/confirm/freeze). Everything else stays strong_verified."""
import pytest
import seeded
from test_voice_callstate import yes, DOB, act, dob, handoff, keypad, make_env, record, second_call, state, unit, voice
from test_voice_callstate import staff_file  # noqa: F401

from synapse.callstate.voiceprints import VoicePrints

STRONG_ONLY = ("get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card", "order_card")
BLOCK = ("list_cards", "request_freeze", "confirm_freeze", "freeze_card")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")


def joined_by_voice(env):
    assert voice(env, "C1001", unit(0)).json() == {"verified": True} and record(env)["tier"] == "voice_verified"
    assert handoff(env, "lost_card").json() == {"allowed": True}
    env.c.post(f"/calls/{env.id}/joined", json={"agent": "lost_card"}, headers=env.auth)


def dob_at_menu(env, iso):
    """lost_card cannot verify: the caller goes back to the entry agent for the date of birth, then returns."""
    assert handoff(env, "front_door").json() == {"allowed": True}
    env.c.post(f"/calls/{env.id}/joined", json={"agent": "front_door"}, headers=env.auth)
    r = dob(env, iso)
    assert handoff(env, "lost_card").json() == {"allowed": True}
    env.c.post(f"/calls/{env.id}/joined", json={"agent": "lost_card"}, headers=env.auth)
    return r


def test_an_enrolled_voice_blocks_a_card_without_the_date_of_birth(tmp_path, on):
    env = make_env(tmp_path)
    joined_by_voice(env)
    for name in BLOCK:
        assert act(env, name, "card-1").status_code == 200, name


def test_state_carries_the_tier_for_memory_and_the_voice_caller_is_refused_recall_by_policy(tmp_path, on):
    from dataclasses import replace
    from synapse.policy.engine import authorize
    from synapse.policy.rules import ACTIONS, RULES
    from policy_cases import AGENT_MEM, CALL_ID, ctx, facts
    from synapse.policy.model import Resource
    env = make_env(tmp_path)
    joined_by_voice(env)
    assert state(env)["tier"] == "voice_verified"
    assert dob_at_menu(env, DOB).status_code == 200 and state(env)["tier"] == "strong_verified"
    res = Resource("call", CALL_ID, attrs={})
    for tier, allow in (("voice_verified", False), ("strong_verified", True)):
        d = authorize(AGENT_MEM, "memory.recall", res, ctx(facts(tier=tier)), rules=RULES, actions=ACTIONS)
        assert d.allow is allow, tier


def test_the_card_last4_is_masked_below_strong_and_shown_after_the_date_of_birth(tmp_path, on):
    env = make_env(tmp_path)
    joined_by_voice(env)
    cards = act(env, "list_cards").json()["cards"]
    assert cards and all(c["last4"] == "****" for c in cards)
    assert act(env, "request_freeze", "card-1").json()["last4"] == "****"
    assert dob_at_menu(env, DOB).status_code == 200
    assert all(c["last4"] != "****" for c in act(env, "list_cards").json()["cards"])


def test_a_template_with_no_consent_or_a_revoked_one_grants_no_block_authority(tmp_path, on):
    env = make_env(tmp_path, consent=False)  # a template enrolled before consent was recorded
    assert voice(env, "C1001", unit(0)).json()["verified"] is False and record(env)["tier"] == "unverified"
    env = make_env(tmp_path, name="b")
    with env.app.state.store.tx():
        env.app.state.bank.execute("UPDATE voice_consent SET revoked_at=2.0 WHERE customer_id='C1001'")
    assert voice(env, "C1001", unit(0)).json()["verified"] is False and record(env)["tier"] == "unverified"
    env = make_env(tmp_path, name="c")  # consent on record: the same probe verifies
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}


def test_the_same_voice_is_still_refused_account_data_replacement_order_and_dispute(tmp_path, on):
    env = make_env(tmp_path)
    joined_by_voice(env)
    for name in STRONG_ONLY:
        r = act(env, name, "card-1")
        assert r.status_code == 403 and "tier too low" in r.json()["detail"], name
    assert dob_at_menu(env, DOB).status_code == 200 and record(env)["tier"] == "strong_verified"
    assert act(env, "request_order_card", "card-1").status_code != 403  # the date of birth opens it


def test_flag_off_nothing_changes_voice_alone_is_refused_everything(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_VOICE_ENROL", raising=False)
    env = make_env(tmp_path)
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    r = handoff(env, "lost_card")
    assert r.status_code == 403 and "tier too low: needs strong_verified" in r.json()["detail"]
    view = seeded.lost_card_view()
    assert view.entry_tier("lost_card") == "strong_verified" and all(view.action_tier("lost_card", a) == "strong_verified" for a in BLOCK + STRONG_ONLY)


def test_an_unenrolled_caller_and_a_voice_below_the_threshold_are_still_asked(tmp_path, on):
    env = make_env(tmp_path, VoicePrints({"C1002": unit(1)}))  # C1001 has no voiceprint
    assert voice(env, "C1001", unit(0)).json()["verified"] is False
    assert handoff(env, "lost_card").status_code == 403
    env = make_env(tmp_path, name="b")
    assert voice(env, "C1001", unit(3)).json()["verified"] is False  # a different voice: score 0 under the 0.5 threshold
    assert handoff(env, "lost_card").status_code == 403 and record(env)["tier"] == "unverified"


def test_the_tiers_the_pin_gives(on):
    view = seeded.lost_card_view()
    assert seeded.activeset().agents["lost_card"][1].entry_tier == "strong_verified"  # the strong default is untouched
    assert view.entry_tier("lost_card") == "voice_verified"
    assert {a: view.action_tier("lost_card", a) for a in BLOCK + STRONG_ONLY} == {**dict.fromkeys(BLOCK, "voice_verified"),
                                                                              **dict.fromkeys(STRONG_ONLY, "strong_verified")}


def test_forget_my_voice_then_the_next_call_asks_the_questions_again(tmp_path, on):
    env = make_env(tmp_path)
    assert keypad(env).status_code == 200  # forget needs strong
    yes(env)
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth).json() == {"deleted": True}
    nxt = second_call(env)
    assert voice(nxt, "C1001", unit(0)).json()["verified"] is False
    assert handoff(nxt, "lost_card").status_code == 403


def test_masked_card_readback_says_no_digits_and_does_not_raise():
    from synapse.workers import lines
    assert lines.readback("debit", "****") == "I'll freeze your debit card. Shall I go ahead?"
    assert lines.order_readback("debit", "****") == "I'll order a replacement for your debit card. Shall I go ahead?"
    assert lines.frozen_line("debit", "****") == "Done. Your debit card is now frozen."
    assert lines.order_done("debit", "****") == "Done. A replacement for your debit card is on its way."
    assert "card-1: debit card, active" in lines.cards_rows([{"card": "card-1", "kind": "debit", "last4": "****", "status": "active"}])
    for bad in ("***", "12*4", "****1", ""):
        with pytest.raises(ValueError):
            lines.readback("debit", bad)


def voice_freezer(tmp_path, monkeypatch):
    from fake_llm import call
    from session_harness import lost_card_harness
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1"),
                                               call("order a new one", "order_replacement_card", card="card-1")])
    h.app.state.calls[h.call_id]["record"].tier = "voice_verified"  # a voice match, no date of birth
    return h


def test_a_voice_verified_callers_freeze_completes_through_the_confirmation(tmp_path, monkeypatch):
    from synapse.workers import lines
    h = voice_freezer(tmp_path, monkeypatch)
    h.run("freeze my debit card")
    h.run("Yes please")
    assert lines.readback("debit", "****") in h.assistant_texts() and lines.FREEZE_FAILED not in h.assistant_texts()
    assert h.card("card-1") == "frozen" and lines.frozen_line("debit", "****") in h.assistant_texts()


def test_a_voice_verified_caller_is_refused_a_replacement_order_and_the_readback_never_crashes(tmp_path, monkeypatch):
    h = voice_freezer(tmp_path, monkeypatch)
    h.run("freeze my debit card")  # consumes the first scripted response
    h.run("No")
    h.run("order a new one")
    assert h.app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 0


class ViaCallState:
    """The memory service's view of a real call-state app: the same GET /state the HTTP client makes."""
    def __init__(self, env):
        self.env = env

    def get_state(self, call_id, token, caller_sid=""):
        r = self.env.c.get(f"/calls/{call_id}/state", headers={"Authorization": f"Bearer {token}", "X-Caller-Sid": caller_sid})
        if r.status_code in (401, 403, 404, 409):
            raise PermissionError
        return r.json()


def memory_client(env, tmp_path):
    from fastapi.testclient import TestClient
    from synapse.memory.app import create_app
    return TestClient(create_app(ViaCallState(env), str(tmp_path / "m.db")))


def test_memory_route_with_a_real_voice_verified_call(tmp_path, on):
    env = make_env(tmp_path)
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    m = memory_client(env, tmp_path)
    url, hdr = f"/calls/{env.id}/memory", {"Authorization": env.auth["Authorization"], "X-Caller-Sid": "PA_first"}
    assert m.post(url, json={"kind": "summary", "text": "x"}, headers=hdr).status_code == 200  # saving is not tier-gated
    r = m.get(url, headers=hdr)
    assert r.status_code == 403 and r.json()["detail"] == "caller not verified"
    assert dob(env, DOB).status_code == 200
    assert m.get(url, headers=hdr).status_code == 200


def test_the_state_answer_carries_the_demo_switch_only_when_it_is_on(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    monkeypatch.delenv("SYNAPSE_VOICE_AS_STRONG", raising=False)
    assert "voice_as_strong" not in state(env)
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", "1")
    assert state(env)["voice_as_strong"] is True


def voice_failures(env, cid):
    return env.app.state.bank.execute("SELECT voice_failures FROM customers WHERE id=?", (cid,)).fetchone()[0]


def test_a_probe_for_a_customer_with_no_template_or_no_consent_does_not_count_toward_the_lockout(tmp_path, on):
    env = make_env(tmp_path, VoicePrints({"C1001": unit(0)}), consent=False)  # C1001: template, no consent; C1002: neither
    for cid in ("C1001", "C1002"):
        assert voice(env, cid, unit(3)).json()["verified"] is False
    assert voice_failures(env, "C1001") == voice_failures(env, "C1002") == 0
    env = make_env(tmp_path, VoicePrints({"C1001": unit(0)}), name="b")  # template and consent: a wrong voice counts
    assert voice(env, "C1001", unit(3)).json()["verified"] is False and voice_failures(env, "C1001") == 1


def test_the_consent_of_another_customer_grants_no_voice_authority(tmp_path, on):
    env = make_env(tmp_path, consent=False)  # C1001 has a template and no consent
    with env.app.state.store.tx():
        env.app.state.bank.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES ('C1002','x',1.0)")
    assert voice(env, "C1001", unit(0)).json()["verified"] is False and record(env)["tier"] == "unverified"


@pytest.mark.parametrize("junk", ["0", "true", "yes", "", "01", "True"])
def test_junk_flag_values_stay_off(monkeypatch, junk):
    from synapse import tiers
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", junk)
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", junk)
    assert not tiers.voice_block() and not tiers.voice_as_strong()
    assert seeded.lost_card_view().entry_tier("lost_card") == "strong_verified" and not tiers.tier_ok("voice_verified", "get_balance")
    assert tiers.min_tier("list_cards") == "strong_verified"


def test_an_unknown_key_is_never_overridable_and_an_unknown_tier_is_refused(monkeypatch):
    from synapse import tiers
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", "1")
    assert not tiers.tier_ok("voice_verified", "no.such.key", "strong_verified")
    assert not tiers.admitted_by_flag("voice_verified", "no.such.key", "strong_verified")
    with pytest.raises(KeyError):
        tiers.min_tier("no.such.key")
    with pytest.raises(ValueError):
        tiers.tier_ok("root", "get_balance")


def test_staff_views_show_the_true_tier_with_the_demo_switch_on(tmp_path, monkeypatch, staff_file):  # noqa: F811
    from test_voice_callstate import STAFF
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", "1")
    env = make_env(tmp_path)
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    assert env.c.get(f"/staff/calls/{env.id}/state", headers=STAFF).json()["tier"] == "voice_verified"
    assert env.c.get(f"/staff/calls/{env.id}", headers=STAFF).json()["tier"] == "voice_verified"
    assert {i["tier"] for i in env.c.get("/staff/calls", headers=STAFF).json()["items"] if i["id"] == env.id} == {"voice_verified"}


def _freeze_tiers(config=None) -> dict:
    """The block actions' pinned tiers when lost_card grants a request_freeze tool block with this config."""
    from dataclasses import replace
    from synapse.callstate.studiopin import pin_agents
    from synapse.studio.blocks.tool import ToolConfig, ToolDef
    aset = seeded.activeset()
    if config:
        lock, td = aset.tools["request_freeze"]
        td = ToolDef(name=td.name, impl=td.impl, title=td.title, config=ToolConfig(**config))
        aset = replace(aset, tools={**aset.tools, "request_freeze": (lock, td)})
    lock = aset.agents["lost_card"][0]
    pin = pin_agents({"agent:lost_card": {"version": lock.version, "sha256": lock.sha256}}, aset)["lost_card"]
    return {a: pin["action_tiers"][a] for a in ("request_freeze", "confirm_freeze", "freeze_card")}


def test_an_explicit_strong_tool_holds_with_the_voice_block_on(on):
    """A tool block that does not say it follows the voice table keeps its own tier, even when it equals the impl's floor."""
    assert set(_freeze_tiers({"min_tier": "strong_verified", "max_calls": 2}).values()) == {"strong_verified"}


def test_only_the_explicit_voice_table_setting_lowers_a_freeze(on):
    assert set(_freeze_tiers().values()) == {"voice_verified"}  # the built-in tool, as before
    assert set(_freeze_tiers({"min_tier": "strong_verified", "max_calls": 2, "voice_table": True}).values()) == {"voice_verified"}


def test_voice_table_is_refused_on_a_tool_with_no_block_action():
    from synapse.studio.blocks.tool import ToolConfig, ToolDef, validate_tool
    td = ToolDef(name="bal", impl="check_balance", title="Balance", config=ToolConfig(min_tier="strong_verified", max_calls=1, voice_table=True))
    assert [i.code for i in validate_tool(td)] == ["voice_table_not_allowed"]


def _lost_card_entry(off: tuple[str, ...]) -> str:
    """lost_card's pinned entry tier when the named tool blocks have voice_table off."""
    from dataclasses import replace
    from synapse.callstate.studiopin import pin_agents
    aset = seeded.activeset()
    tools = dict(aset.tools)
    for g in off:
        lock, td = tools[g]
        tools[g] = (lock, td.model_copy(update={"config": td.config.model_copy(update={"voice_table": False})}))
    aset = replace(aset, tools=tools)
    lock = aset.agents["lost_card"][0]
    return pin_agents({"agent:lost_card": {"version": lock.version, "sha256": lock.sha256}}, aset)["lost_card"]["entry_tier"]


def test_entry_is_lowered_only_by_a_block_action_from_a_voice_table_tool(on):
    assert _lost_card_entry(()) == "voice_verified"
    assert _lost_card_entry(("request_freeze",)) == "voice_verified"  # list_cards still follows the table
    assert _lost_card_entry(("list_cards", "request_freeze")) == "strong_verified"
