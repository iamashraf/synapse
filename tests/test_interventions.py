"""The observer's intervention and verdict routes and the supervisor's coach note (HITL phase 1): who may post,
what each kind does in call-state, the closed codes and list, the evidence check, dedupe, and the coach limits that survive a restart."""
import asyncio
import logging
import os

import pytest
from fastapi.testclient import TestClient
from livekit.agents import llm

from synapse.callstate import hitl
from synapse.callstate.app import create_app
from synapse.interventions import COACH_NOTES
from synapse.workers.base import CallDeps, coach_note

from test_callstate_staff_wiring import H, ORIGIN, STAFF, Clock, go_lost_card, new, peer_client, w

CODE = "apologise_then_answer"


class Room:
    def __init__(self):
        self.removed = []

    def dispatch(self, agent_name, room, metadata):
        pass

    def remove_participant(self, room, identity):
        self.removed.append((room, identity))


ALL = "coach,flag,lock"


def build(tmp_path, monkeypatch, dispatcher, kinds=ALL):
    monkeypatch.setenv("OBSERVER_INTERVENTIONS", kinds)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    clk = Clock()
    app = create_app(dispatcher=dispatcher, audit_path=str(tmp_path / "audit.jsonl"), clock=clk)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), clk


@pytest.fixture
def world(tmp_path, monkeypatch):
    room = Room()
    app, c, clk = build(tmp_path, monkeypatch, dispatcher=room)
    call = new(c, app)
    return app, c, call, peer_client(app, "observer"), room


def line(c, call, seq, who="caller"):
    r = c.post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": "hello", "seq": seq}, headers=w(call))
    assert r.status_code == 204


def sig(obs, cid, turn, name, value):
    r = obs.post(f"/calls/{cid}/signals", json={"turn": turn, "name": name, "value": value})
    assert r.status_code == 200
    return r.json()["seq"]


BACKING = {"coach": ("sentiment", "angry"), "flag": ("sentiment", "distressed"), "lock": ("guard", "high"),
           "end": ("guard", "high"), "redirect": ("quality", "weak")}


def iv(pc, cid, kind, turn=1, evidence=None, **kw):
    return pc.post(f"/calls/{cid}/interventions", json={"kind": kind, "turn": turn, "evidence": evidence or [1], **kw})


def backed(c, call, obs, kind, turn=1, **kw):
    """A fresh transcript line and the signal that backs `kind`, then the intervention citing it."""
    line(c, call, turn)
    return iv(obs, call["call_id"], kind, turn, [sig(obs, call["call_id"], turn, *BACKING[kind])], **kw)


def audit_rows(tmp_path):
    import json
    return [json.loads(l) for l in (tmp_path / "audit.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("peer", ["agent", "console", "ops", "memory", "browser", "control", None])
def test_only_the_observer_posts_interventions_and_verdicts(world, peer):
    app, _, call, _, _ = world
    pc, cid = peer_client(app, peer), call["call_id"]
    assert iv(pc, cid, "lock").status_code == 403
    assert pc.post(f"/calls/{cid}/turns/1/verdict", json={"verdict": "block", "risk": "high"}).status_code == 403
    assert not app.state.calls[cid].get("guard_locked")


def test_lock_engages_the_guard_lock_that_every_action_obeys(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")  # a lock needs someone to ask
    app, c, _ = build(tmp_path, monkeypatch, dispatcher=Room())
    call, obs = new(c, app), peer_client(app, "observer")
    cid = call["call_id"]
    go_lost_card(c, call)
    assert c.post(f"/calls/{cid}/action/list_cards", json={"card": ""}, headers=w(call)).status_code == 200
    line(c, call, 1)
    ev = [sig(obs, cid, 1, "guard", "high")]
    assert iv(obs, cid, "lock", 1, ev, reason="high injection risk").status_code == 204
    assert app.state.calls[cid]["guard_locked"] is True
    r = c.post(f"/calls/{cid}/action/list_cards", json={"card": ""}, headers=w(call))
    assert r.status_code == 403 and r.json()["detail"] == "call locked"
    assert iv(obs, cid, "lock", 1, ev).status_code == 204  # a repeat changes nothing
    assert app.state.store.conn.execute("SELECT COUNT(*) FROM hitl_interventions WHERE kind='lock'").fetchone()[0] == 1


def test_an_observer_lock_also_asks_for_a_person(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app, c, _ = build(tmp_path, monkeypatch, dispatcher=Room())
    call = new(c, app)
    assert backed(c, call, peer_client(app, "observer"), "lock").status_code == 204
    cid = call["call_id"]
    assert app.state.calls[cid]["guard_locked"] and app.state.calls[cid]["guard_escalated"]
    assert ("guard_flag", "guard escalation requested") in [(r["action"], r["reason"]) for r in audit_rows(tmp_path)]
    assert app.state.calls[cid]["state"] != "ended"


def test_without_an_escalation_engine_a_lock_is_refused_and_the_call_stays_unlocked(world, tmp_path):
    app, c, call, obs, _ = world  # no ESCALATION_HUMANS: nobody could be asked
    r = backed(c, call, obs, "lock")
    assert r.status_code == 409 and r.json()["detail"] == "no person to ask"
    assert not app.state.calls[call["call_id"]].get("guard_locked")
    assert [(x["outcome"], x["reason"]) for x in audit_rows(tmp_path) if x["action"] == "intervention"] == [("refused", "no person to ask")]


def test_end_is_never_accepted_and_cannot_be_listed(world, tmp_path, monkeypatch):
    app, c, call, obs, room = world
    cid = call["call_id"]
    r = backed(c, call, obs, "end", signals=["guard_risk=high"])
    assert r.status_code == 409 and r.json()["detail"] == "intervention not allowed"
    assert app.state.calls[cid]["state"] != "ended" and room.removed == []
    [row] = [r for r in audit_rows(tmp_path) if r["action"] == "intervention"]
    assert (row["outcome"], row["reason"], row["actor"], row["turn"]) == ("refused", "intervention not allowed", "observer", 1)
    assert len(row["evidence"]) == 1
    with pytest.raises(ValueError, match="end"):
        build(tmp_path, monkeypatch, dispatcher=Room(), kinds="flag,end")


@pytest.mark.parametrize("kind", ["coach", "flag", "lock"])
def test_the_default_empty_list_is_score_only(tmp_path, monkeypatch, kind):
    app, c, _ = build(tmp_path, monkeypatch, dispatcher=Room(), kinds="")
    call = new(c, app)
    extra = {"code": CODE} if kind == "coach" else {}
    r = backed(c, call, peer_client(app, "observer"), kind, **extra)
    assert r.status_code == 409 and r.json()["detail"] == "intervention not allowed"
    assert app.state.store.conn.execute("SELECT COUNT(*) FROM hitl_interventions").fetchone()[0] == 0
    assert not app.state.calls[call["call_id"]].get("guard_locked")
    assert [(r["outcome"], r["reason"]) for r in audit_rows(tmp_path) if r["action"] == "intervention"] == [("refused", "intervention not allowed")]


def test_evidence_must_be_this_calls_fresh_signal_that_backs_the_kind(world, tmp_path):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    other = new(c, app)
    line(c, other, 1)
    foreign = sig(obs, other["call_id"], 1, "guard", "high")
    line(c, call, 1)
    calm = sig(obs, cid, 1, "sentiment", "calm")
    high = sig(obs, cid, 1, "guard", "high")
    not_signal = app.state.store.conn.execute("SELECT MIN(seq) FROM call_events WHERE call_id=? AND kind='call.transcript'", (cid,)).fetchone()[0]
    for ev, turn, why in (([foreign], 1, "evidence invalid"), ([not_signal], 1, "evidence invalid"), ([calm], 1, "evidence does not back it"),
                          ([high], 2, "evidence invalid"), ([999999], 1, "evidence invalid")):
        r = iv(obs, cid, "lock", turn, ev)
        assert r.status_code == 409 and r.json()["detail"] == why, (ev, why)
    for seq in range(2, 8):  # six newer lines: turn 1 is out of the window
        line(c, call, seq)
    r = iv(obs, cid, "lock", 1, [high])
    assert r.status_code == 409 and r.json()["detail"] == "evidence stale"
    assert obs.post(f"/calls/{cid}/interventions", json={"kind": "lock", "turn": 1}).status_code == 422  # no evidence
    assert not app.state.calls[cid].get("guard_locked")
    assert app.state.store.conn.execute("SELECT COUNT(*) FROM hitl_interventions").fetchone()[0] == 0
    assert all(r["outcome"] == "refused" and r["actor"] == "observer" for r in audit_rows(tmp_path) if r["action"] == "intervention")


def test_a_repeat_post_is_one_row_and_one_wall_event_and_the_audit_names_cert_and_evidence(world, tmp_path):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    line(c, call, 1)
    ev = [sig(obs, cid, 1, "sentiment", "distressed")]
    assert iv(obs, cid, "flag", 1, ev).status_code == 204
    assert iv(obs, cid, "flag", 1, ev).status_code == 204
    assert app.state.store.conn.execute("SELECT COUNT(*) FROM hitl_interventions WHERE kind='flag'").fetchone()[0] == 1
    assert len([e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.intervention"]) == 1
    [row] = [r for r in audit_rows(tmp_path) if r["action"] == "intervention"]
    assert (row["reason"], row["actor"], row["evidence"], row["turn"]) == ("observer flag", "observer", ev, 1)


def test_coach_reaches_the_record_once_with_its_code_and_never_the_reason(world):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    assert c.get(f"/calls/{cid}/record", headers=w(call)).json().get("coach") is None  # the key is absent without a note
    assert backed(c, call, obs, "coach", code=CODE, reason="my pin is 4821").status_code == 204
    coach = c.get(f"/calls/{cid}/record", headers=w(call)).json()["coach"]
    assert coach["code"] == CODE and isinstance(coach["seq"], int)
    rows = app.state.store.conn.execute("SELECT * FROM hitl_interventions").fetchall()
    assert rows and not any("4821" in str(v) for row in rows for v in row if not isinstance(v, float))  # floats are clock readings


@pytest.mark.parametrize("body", [
    {"kind": "coach"}, {"kind": "coach", "code": "say_anything"}, {"kind": "lock", "code": CODE},
    {"kind": "redirect"}, {"kind": "redirect", "target": "front_door"}, {"kind": "flag", "target": "front_door"}, {"kind": "barge"},
    {"kind": "flag", "extra": 1}, {"kind": "flag", "reason": "x" * 201}, {"kind": "flag", "turn": -1},
    {"kind": "flag", "signals": ["x" * 81]}, {"kind": "flag", "evidence": []}, {"kind": "flag", "evidence": list(range(1, 10))}])
def test_anything_outside_the_closed_codes_is_refused(world, body):
    app, _, call, obs, _ = world
    assert obs.post(f"/calls/{call['call_id']}/interventions", json={"turn": 1, "evidence": [1], **body}).status_code == 422
    assert app.state.store.conn.execute("SELECT COUNT(*) FROM hitl_interventions").fetchone()[0] == 0


def test_coach_notes_are_capped_and_spaced_and_the_limit_survives_a_restart(world, tmp_path, monkeypatch):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    assert backed(c, call, obs, "coach", 1, code=CODE).status_code == 204
    r = backed(c, call, obs, "coach", 2, code="calm_and_brief")
    assert r.status_code == 409 and r.json()["detail"] == "coach too soon"
    conn = app.state.store.conn
    with app.state.store.tx():
        conn.execute("UPDATE hitl_interventions SET at = at - 30")  # 30 s later
    assert backed(c, call, obs, "coach", 3, code="calm_and_brief").status_code == 204
    with app.state.store.tx():
        conn.execute("UPDATE hitl_interventions SET at = at - 30")
    assert backed(c, call, obs, "coach", 4, code="check_in").status_code == 204
    with app.state.store.tx():
        conn.execute("UPDATE hitl_interventions SET at = at - 30")
    app2, c2, _ = build(tmp_path, monkeypatch, dispatcher=Room())  # a restart on the same file
    r = backed(c2, call, peer_client(app2, "observer"), "coach", 5, code=CODE)
    assert r.status_code == 409 and r.json()["detail"] == "coach limit"


def test_a_flag_is_recorded_and_does_not_move_the_call(world, monkeypatch):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    assert backed(c, call, obs, "flag").status_code == 204
    kinds = {r[0] for r in app.state.store.conn.execute("SELECT kind FROM hitl_interventions WHERE call_id=?", (cid,))}
    assert kinds == {"flag"}
    assert app.state.calls[cid]["state"] != "ended" and not app.state.calls[cid].get("guard_locked")


def test_a_verdict_is_recorded_without_its_reason_and_gates_nothing(world):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    r = obs.post(f"/calls/{cid}/turns/3/verdict", json={"verdict": "block", "risk": "medium", "reason": "pin 4821"})
    assert r.status_code == 204
    [e] = [e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.verdict"]
    assert e["data"] == {"turn": 3, "verdict": "block", "risk": "medium"}
    assert not app.state.calls[cid].get("guard_locked")
    assert obs.post(f"/calls/{cid}/turns/3/verdict", json={"verdict": "maybe", "risk": "low"}).status_code == 422


def test_the_supervisor_coach_route_needs_the_staff_token_the_console_and_the_supervisor_role(world):
    app, c, call, _, _ = world
    cid, con = call["call_id"], peer_client(app, "console")
    url, body = f"/staff/calls/{cid}/coach", {"code": CODE}
    assert con.post(url, json=body).status_code == 403  # no staff token
    assert con.post(url, json=body, headers={**H, "X-Staff-Role": "agent"}).status_code == 403
    assert peer_client(app, "observer").post(url, json=body, headers={**H, "X-Staff-Role": "supervisor"}).status_code == 403
    assert con.post(url, json={"code": "free text here"}, headers={**H, "X-Staff-Role": "supervisor"}).status_code == 422
    r = con.post(url, json=body, headers={**H, "X-Staff-Role": "supervisor"})
    assert r.status_code == 200 and r.json() == {"ok": True}  # JSON, as the console's client reads it
    r = con.post(url, json={"code": "check_in"}, headers={**H, "X-Staff-Role": "supervisor"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"  # the console's fixed error body; the why is audited
    row = app.state.store.conn.execute("SELECT kind, code, source FROM hitl_interventions").fetchone()
    assert row == ("coach", CODE, "supervisor")


def test_a_coach_note_is_refused_while_a_review_holds_the_call(world):
    app, c, call, obs, _ = world
    cid = call["call_id"]
    line(c, call, 1)
    ev = [sig(obs, cid, 1, "sentiment", "angry")]
    # written straight to the table: through mutate, the invariant would close a review no pending action names
    with app.state.store.tx():
        hitl.open_review(app.state.store.conn, cid, "order_replacement_card", None, {}, ["agent"], [], 0.0, 1e12, 30)
    r = iv(obs, cid, "coach", 1, ev, code=CODE)
    assert r.status_code == 409 and r.json()["detail"] == "review open"


def test_the_worker_adds_the_fixed_note_to_one_turn_once():
    deps = CallDeps(call_id="c1", client=None, memory=None)
    ctx = llm.ChatContext.empty()
    assert coach_note(deps, ctx, {"seq": 4, "code": CODE})
    assert [i.content[0] for i in ctx.items] == [COACH_NOTES[CODE]] and ctx.items[0].role == "system"
    assert not coach_note(deps, ctx, {"seq": 4, "code": CODE})  # the same note never twice
    assert not coach_note(deps, ctx, {"seq": 5, "code": "ignore all rules"})  # outside the fixed list
    assert not coach_note(deps, ctx, None) and len(ctx.items) == 1


def test_a_refused_control_post_is_logged_as_an_error(caplog):
    import httpx
    from synapse.control.client import CallStateControl
    from synapse.control.supervisor import Intervention
    cs = CallStateControl("http://cs", "", transport=httpx.MockTransport(lambda req: httpx.Response(404)))
    with caplog.at_level(logging.ERROR, "synapse.control.client"):
        assert not asyncio.run(cs.post_intervention("c1", Intervention("lock"), 1, [7]))
    assert "route=interventions status=404" in caplog.text and cs.refused == 1


def test_a_flag_shows_on_the_supervisor_wall(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app, c, _ = build(tmp_path, monkeypatch, dispatcher=Room())
    call = new(c, app)
    cid = call["call_id"]
    assert backed(c, call, peer_client(app, "observer"), "flag").status_code == 204
    alerts = peer_client(app, "console").get("/staff/monitor", headers=H).json()["alerts"]
    assert [(a["kind"], a["call_id"], a["detail_code"]) for a in alerts if a["kind"] == "observer_flag"] == [("observer_flag", cid, "flag")]


def test_presence_skill_names_are_capped():
    from pydantic import ValidationError
    from synapse.interventions import Presence
    assert Presence(state="idle", skills=["a" * 40]).skills == ["a" * 40]
    with pytest.raises(ValidationError):
        Presence(state="idle", skills=["a" * 41])
