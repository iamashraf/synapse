import ast
import inspect
import pathlib
import re
import sys
from dataclasses import replace

import pytest

from synapse.escalation import machine as m
from synapse.escalation.model import Escalation, Snapshot

NOW = 1000.0
SNAP = Snapshot(ring_s=20, max_wait_s=180, sl_target_s=30, wrapup_s=120, skills=(), skill_fallback_s=60, hours_open=True)


def ctx(signed_in=True, open_now=True, hold_s=0.0):
    return m.StepCtx(now=NOW, signed_in=signed_in, open_now=open_now, snap=SNAP, hold_s=hold_s)


def esc(state, **kw):
    base = dict(eid="a" * 12, call_id="c1", kind="human", qid="general", state=state, priority="normal",
                trigger="caller_request", reason="asked_for_person", queued_at=900.0, offered_to=None,
                offer_expires=None, owner=None, accepted_at=None, connect_deadline=None, live_at=None,
                ended_at=None, outcome=None, declined_by=(), attachment=None, snapshot=SNAP,
                max_wait_at=1080.0, last_directive_at=None, media_lost_since=None)
    base.update(kw)
    return Escalation(**base)


TRIG = m.Trigger("caller_request", "asked_for_person", "normal")


def do(state, ev, e=None, **c):
    return m.step(state, ev, e, ctx(**c))


def test_R1_trigger_with_nobody_signed_in_is_unstaffed_with_the_nobody_line():
    mv = do(None, TRIG, signed_in=False)
    assert (mv.new_state, mv.row) == ("unstaffed", "R1")
    assert mv.effects == (m.Say("nobody"), m.SetMode("active"))


def test_R2_trigger_outside_hours_is_unstaffed_with_the_outside_hours_line():
    mv = do(None, TRIG, open_now=False)
    assert (mv.new_state, mv.row) == ("unstaffed", "R2")
    assert mv.effects == (m.Say("outside_hours"), m.SetMode("active"))


def test_R2_comes_before_R1_when_both_apply():
    mv = do(None, TRIG, signed_in=False, open_now=False)
    assert mv.row == "R2" and m.Say("outside_hours") in mv.effects


def test_R22_trigger_with_nobody_signed_in_and_a_hold_window_queues_with_the_holding_line_until_the_window():
    mv = do(None, TRIG, signed_in=False, hold_s=75)
    assert (mv.new_state, mv.row) == ("queued", "R22")
    assert mv.effects == (m.Say("holding"), m.SetMode("waiting"), m.Deadline("max_wait", NOW + 75))
    assert do(None, TRIG, signed_in=False, hold_s=900).effects[2] == m.Deadline("max_wait", NOW + 180)  # never past the queue's own wait


def test_R22_never_holds_outside_hours_and_no_window_keeps_R1():
    assert do(None, TRIG, signed_in=False, open_now=False, hold_s=75).row == "R2"
    assert do(None, TRIG, signed_in=False, hold_s=0).row == "R1"


def test_R23_a_hold_window_that_ends_unanswered_is_unstaffed_with_the_nobody_line():
    held = esc("queued", snapshot=replace(SNAP, hold=True))
    mv = do("queued", m.MaxWait(), held)
    assert (mv.new_state, mv.row) == ("unstaffed", "R23")
    assert mv.effects == (m.Say("nobody"), m.SetMode("active"))
    assert do("queued", m.MaxWait(), esc("queued")).row == "R10"  # a normal queue wait still times out as before


def test_R3_trigger_queues_says_queued_sets_waiting_and_the_max_wait_deadline():
    mv = do(None, TRIG)
    assert (mv.new_state, mv.row) == ("queued", "R3")
    assert mv.effects == (m.Say("queued"), m.SetMode("waiting"), m.Deadline("max_wait", NOW + 180))


def test_R4_offer_reserves_the_agent_and_sets_the_ring_deadline():
    mv = do("queued", m.Offer("ann"), esc("queued"))
    assert (mv.new_state, mv.row) == ("offered", "R4")
    assert mv.effects == (m.SetPresence("ann", "reserved"), m.Deadline("ring", NOW + 20))


def test_R5_decline_returns_to_queued_agent_ready_and_remembers_the_decline():
    mv = do("offered", m.Decline("ann"), esc("offered", offered_to="ann"))
    assert (mv.new_state, mv.row) == ("queued", "R5")
    assert mv.effects == (m.SetPresence("ann", "ready"), m.AddDeclined("ann"))


def test_R5_a_decline_because_the_page_left_does_not_bar_the_agent():
    mv = do("offered", m.Decline("ann", left=True), esc("offered", offered_to="ann"))
    assert (mv.new_state, mv.row, mv.effects) == ("queued", "R5", (m.SetPresence("ann", "ready"),))


def test_R6_ring_expiry_returns_to_queued_agent_not_ready_missed_offer():
    mv = do("offered", m.RingExpired("ann"), esc("offered", offered_to="ann"))
    assert (mv.new_state, mv.row) == ("queued", "R6")
    assert mv.effects == (m.SetPresence("ann", "not_ready", "missed_offer"), m.AddDeclined("ann"))


def test_R7_accept_mints_a_token_says_accepted_and_sets_the_15_second_deadline():
    mv = do("offered", m.Accept("ann"), esc("offered", offered_to="ann"))
    assert (mv.new_state, mv.row) == ("connecting", "R7")
    assert mv.effects == (m.MintToken("ann"), m.Say("accepted"), m.Deadline("connect", NOW + 15))


def test_R8_track_seen_goes_live_passive_agent_on_call():
    mv = do("connecting", m.TrackSeen(), esc("connecting", owner="ann"))
    assert (mv.new_state, mv.row) == ("live", "R8")
    assert mv.effects == (m.SetMode("passive"), m.SetPresence("ann", "on_call"), m.OnLive("ann"))


def test_R9_connect_timeout_revokes_requeues_at_the_head_and_marks_connection_lost():
    mv = do("connecting", m.ConnectTimeout(), esc("connecting", owner="ann"))
    assert (mv.new_state, mv.row) == ("queued", "R9")
    assert mv.effects == (m.RevokeToken("ann"), m.SetPresence("ann", "not_ready", "connection_lost"), m.Say("reassure"))
    assert not any(isinstance(f, m.Deadline) for f in mv.effects)


def test_R10_max_wait_returns_with_the_timeout_line_and_active_mode():
    mv = do("queued", m.MaxWait(), esc("queued"))
    assert (mv.new_state, mv.row) == ("returned", "R10")
    assert mv.effects == (m.Say("timeout"), m.SetMode("active"), m.Outcome("timeout"))


def test_R11_cancel_returns_with_active_mode_and_no_line():
    mv = do("queued", m.Cancel(), esc("queued"))
    assert (mv.new_state, mv.row) == ("returned", "R11")
    assert mv.effects == (m.SetMode("active"), m.Outcome("cancelled"))


def test_R12_hand_back_says_back_to_ai_and_returns_agent_wrap_up():
    mv = do("live", m.HandBack(), esc("live", owner="ann"))
    assert (mv.new_state, mv.row) == ("returned", "R12")
    assert mv.effects == (m.Say("back_to_ai"), m.SetMode("active"), m.SetPresence("ann", "wrap_up"), m.Outcome("handed_back"))


def test_R13_media_lost_says_back_to_ai_and_forces_a_note():
    mv = do("live", m.MediaLost(), esc("live", owner="ann"))
    assert (mv.new_state, mv.row) == ("returned", "R13")
    assert mv.effects == (m.Say("back_to_ai"), m.SetMode("active"),
                          m.SetPresence("ann", "wrap_up", forced_note=True), m.Outcome("media_lost"))


def test_R14_takeover_keeps_live_changes_owner_old_agent_wrap_up():
    mv = do("live", m.TakeOver("bob"), esc("live", owner="ann"))
    assert (mv.new_state, mv.row) == ("live", "R14")
    assert mv.effects == (m.SetOwner("bob"), m.SetPresence("ann", "wrap_up"), m.SetPresence("bob", "on_call"))


@pytest.mark.parametrize("state", ["queued", "offered", "connecting", "live"])
def test_R15_call_end_closes_every_open_state(state):
    mv = do(state, m.CallEnded(), esc(state, owner="ann", offered_to="bob"))
    assert (mv.new_state, mv.row) == ("closed", "R15")
    agent = {"queued": (), "offered": (m.SetPresence("bob", "ready"),),
             "connecting": (m.SetPresence("ann", "wrap_up"),), "live": (m.SetPresence("ann", "wrap_up"),)}[state]
    assert mv.effects == (m.SetMode("active"),) + agent + (m.Outcome("call_ended"),)


def test_R16_a_new_trigger_after_returned_opens_a_new_row_and_leaves_the_old_alone():
    old = esc("returned", outcome="timeout")
    mv = do("returned", TRIG, old)
    assert mv.new_state == "queued" and mv.row == "R3"
    assert mv == m.open_escalation(TRIG, ctx())
    assert do("returned", TRIG, old, signed_in=False).new_state == "unstaffed"
    assert old.outcome == "timeout"


def test_R17_reassure_due_keeps_queued():
    mv = do("queued", m.ReassureDue(), esc("queued"))
    assert (mv.new_state, mv.row, mv.effects) == ("queued", "R17", (m.Say("reassure"),))


@pytest.mark.parametrize("state", ["queued", "offered", "connecting", "live"])
def test_R18_second_high_trigger_raises_priority_and_keeps_state(state):
    mv = do(state, m.Trigger("ai_flag", "guard_flag", "high"), esc(state))
    assert (mv.new_state, mv.row, mv.effects) == (state, "R18", (m.RaisePriority(),))


def test_R18_a_normal_trigger_on_a_high_row_does_not_lower_it():
    assert do("queued", TRIG, esc("queued", priority="high")).effects == ()
    assert do("queued", TRIG, esc("queued")).effects == ()
    assert do("queued", TRIG, esc("queued")).row == "R18"


def test_R19_transfer_closes_the_live_row_owner_to_wrap_up_token_revoked_outcome_transferred():
    mv = do("live", m.Transfer("ann", "spec"), esc("live", owner="ann"))
    assert (mv.new_state, mv.row) == ("closed", "R19")
    assert mv.effects == (m.SetMode("active"), m.SetPresence("ann", "wrap_up"), m.RevokeToken("ann"),
                          m.Outcome("transferred"))


@pytest.mark.parametrize("state", ["queued", "offered", "connecting"])
def test_R19_transfer_is_live_only(state):
    assert do(state, m.Transfer("ann", "spec"), esc(state, owner="ann", offered_to="ann")) == m.Refusal("no_row")


def test_R20_open_transfer_queues_says_transferred_and_sets_the_target_max_wait():
    snap = Snapshot(ring_s=20, max_wait_s=300, sl_target_s=30, wrapup_s=120, skills=(), skill_fallback_s=60, hours_open=True)
    c = m.StepCtx(now=NOW, signed_in=True, open_now=True, snap=snap)
    mv = m.open_transfer(c)
    assert (mv.new_state, mv.row) == ("queued", "R20")
    assert mv.effects == (m.Say("transferred"), m.SetMode("waiting"), m.Deadline("max_wait", NOW + 300))
    assert m.step(None, m.Transfer("ann", "spec"), None, c) == mv


ALL_EVENTS = [TRIG, m.Offer("a"), m.Decline("a"), m.RingExpired("a"), m.Accept("a"), m.TrackSeen(),
              m.ConnectTimeout(), m.MaxWait(), m.Cancel(), m.HandBack(), m.MediaLost(), m.TakeOver("a"),
              m.CallEnded(), m.ReassureDue(), m.Transfer("a", "spec")]


@pytest.mark.parametrize("final", ["unstaffed", "returned", "closed"])
def test_final_states_accept_no_event_except_call_end_which_is_a_noop(final):
    for ev in ALL_EVENTS:
        r = do(final, ev, esc(final))
        if isinstance(ev, m.CallEnded):
            assert r.new_state == final and r.effects == ()
        elif isinstance(ev, m.Trigger) and final == "returned":
            assert r.row in ("R1", "R2", "R3", "R22")
        else:
            assert isinstance(r, m.Refusal), (final, ev)


def test_accept_from_queued_is_refused_decline_from_live_is_refused():
    assert do("queued", m.Accept("a"), esc("queued")) == m.Refusal("no_row")
    assert do("live", m.Decline("a"), esc("live")) == m.Refusal("no_row")
    assert do(None, m.Cancel()) == m.Refusal("no_row")


def test_every_event_without_a_row_is_refused_and_every_row_event_is_not():
    for (s, name), row in m.TABLE.items():
        name = name.split(":")[0]
        ev = next(e for e in ALL_EVENTS if type(e).__name__ == name)
        assert not isinstance(do(s, ev, esc(s or "queued", owner="a", offered_to="a")), m.Refusal), (s, name)
    for s in ("queued", "offered", "connecting", "live"):
        for ev in ALL_EVENTS:
            if (s, type(ev).__name__) not in m.TABLE:
                assert isinstance(do(s, ev, esc(s)), m.Refusal), (s, ev)


def test_every_row_of_the_table_has_a_test():
    names = [n for n, f in inspect.getmembers(sys.modules[__name__], inspect.isfunction)]
    tested = {f"R{n}" for name in names for n in re.findall(r"^test_R(\d+)_", name)}
    assert tested == {f"R{i}" for i in range(1, 24)} == set(m.TABLE.values())


def test_table_matches_the_console_spec_rows():
    assert set(m.TABLE.values()) == {f"R{i}" for i in range(1, 24)}
    spec = {"R1": None, "R2": None, "R3": None, "R22": None, "R23": "queued", "R4": "queued", "R5": "offered", "R6": "offered", "R7": "offered",
            "R8": "connecting", "R9": "connecting", "R10": "queued", "R11": "queued", "R12": "live",
            "R13": "live", "R14": "live", "R17": "queued", "R19": "live", "R20": None, "R21": None}
    for (s, _), row in m.TABLE.items():
        if row in spec:
            assert s == spec[row], row
    assert {s for (s, _), r in m.TABLE.items() if r == "R15"} == {"queued", "offered", "connecting", "live"} | {"unstaffed", "returned", "closed"}
    assert {s for (s, _), r in m.TABLE.items() if r == "R18"} == {"queued", "offered", "connecting", "live"}
    assert {s for (s, _), r in m.TABLE.items() if r == "R16"} == {"returned"}


def test_the_effect_set_is_closed():
    got = {n for n, c in inspect.getmembers(m, inspect.isclass) if n in m.EFFECTS_NAMES}
    assert got == {"Say", "SetMode", "SetPresence", "MintToken", "RevokeToken", "OnLive", "Outcome",
                   "RaisePriority", "Deadline", "AddDeclined", "SetOwner"}
    assert {type(f).__name__ for ev in ALL_EVENTS for s in ("queued", "offered", "connecting", "live", None)
            for mv in [do(s, ev, esc(s or "queued", owner="a", offered_to="a"))] if isinstance(mv, m.Move)
            for f in mv.effects} <= got


def test_step_is_pure():
    e = esc("live", owner="ann")
    assert do("live", m.HandBack(), e) == do("live", m.HandBack(), e)
    tree = ast.parse(pathlib.Path(m.__file__).read_text())
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and not n.level}
    assert not mods & {"time", "datetime", "random", "uuid", "secrets", "os"}


def test_R21_take_over_with_no_person_is_live_at_once_with_the_taker_as_owner():
    mv = do(None, m.TakeOver("sue"))
    assert (mv.new_state, mv.row) == ("live", "R21")
    assert mv.effects == (m.SetOwner("sue"), m.SetPresence("sue", "on_call"), m.Say("taken_over"), m.SetMode("passive"))
