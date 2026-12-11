"""What the call story page reads from call-state's explain: every observer signal with its history, the interventions
that landed (durable table) and the turn a coach or intervention audit row was on."""
import pytest

from synapse.console.explain_api import assemble
from test_callstate_staff_wiring import H, peer_client
from test_interventions import line, sig, world  # noqa: F401  (world is a fixture)


def explain(app, cid):
    r = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_explain_reads_every_signal_the_interventions_and_a_refusals_turn(world):  # noqa: F811
    app, c, call, obs, _ = world
    cid = call["call_id"]
    line(c, call, 1)
    sig(obs, cid, 1, "sentiment", "calm")
    sig(obs, cid, 1, "sentiment", "angry")  # a second reading of the same line: both are history
    seqs = [e["seq"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]
    body = {"kind": "coach", "turn": 1, "code": "calm_and_brief", "reason": "angry caller", "signals": [], "evidence": seqs[1:]}
    assert obs.post(f"/calls/{cid}/interventions", json=body).status_code == 204
    assert obs.post(f"/calls/{cid}/interventions", json={**body, "kind": "lock", "code": None}).status_code == 409
    got = explain(app, cid)
    rows = got["observers"]["signals"]
    assert [(r["seq"], r["name"], r["value"], r["turn"], r["reason"]) for r in rows] == [
        (seqs[0], "sentiment", "calm", 1, ""), (seqs[1], "sentiment", "angry", 1, "")]
    assert all(r["at"].endswith("Z") and "tools" not in r for r in rows)
    [iv] = got["observers"]["interventions"]
    assert {k: iv[k] for k in ("kind", "code", "source", "turn")} == {
        "kind": "coach", "code": "calm_and_brief", "source": "observer", "turn": 1}
    assert iv["at"].endswith("Z")
    assert [(d["action"], d["outcome"], d["turn"]) for d in got["items"] if d["action"] in ("coach", "intervention")] == [
        ("coach", "allowed", 1), ("intervention", "refused", 1)]


def test_a_supervisor_outcome_is_kept_with_who_decided_and_is_never_a_score_alert_or_evidence(world):  # noqa: F811
    app, c, call, obs, _ = world
    cid = call["call_id"]
    line(c, call, 1)
    scored = []
    app.state.ctx.scores.put = scored.append  # the Langfuse sink
    post = lambda **kw: obs.post(f"/calls/{cid}/signals", json={"turn": 1, "name": "supervisor", **kw})
    r = post(value="coach", by="rules", code="calm_and_brief", sent=False, reason="angry caller")
    assert r.status_code == 200, r.text
    assert post(value="none", by="model", reason="one odd line, pin 4821").status_code == 200
    first, second = explain(app, cid)["observers"]["signals"]
    assert {k: first[k] for k in ("value", "by", "code", "sent", "reason")} == {
        "value": "coach", "by": "rules", "code": "calm_and_brief", "sent": False, "reason": "angry caller"}
    assert "4821" not in second["reason"] and "code" not in second and "sent" not in second
    assert scored == []
    body = {"kind": "coach", "turn": 1, "code": "calm_and_brief", "evidence": [r.json()["seq"]]}
    assert obs.post(f"/calls/{cid}/interventions", json=body).status_code == 409


@pytest.mark.parametrize("body", [
    {"name": "supervisor", "value": "end"}, {"name": "supervisor", "value": "coach", "code": "be_rude"},
    {"name": "supervisor", "value": "none", "by": "staff"}, {"name": "sentiment", "value": "calm", "by": "rules"},
    {"name": "guard", "value": "none", "sent": True}])
def test_the_supervisor_fields_are_closed_and_its_own(world, body):  # noqa: F811
    app, c, call, obs, _ = world
    assert obs.post(f"/calls/{call['call_id']}/signals", json={"turn": 1, **body}).status_code == 422


def assembled(found):
    call = {"state": "live", "transcript": [{"seq": 2, "who": "agent", "text": "Hello.", "at": "2026-12-08T10:00:05Z"}]}
    return assemble("c" * 32, {"call": call, "decisions": found, "worker": {"state": "ok", "items": [], "engine": None},
                               "cost": None})


SIGNAL = {"seq": 7, "at": "2026-12-08T10:00:01Z", "name": "supervisor", "value": "coach", "turn": 1, "reason": "angry caller",
          "by": "rules", "code": "calm_and_brief", "sent": False}


def test_the_console_passes_signals_interventions_and_a_decisions_turn_and_drops_only_a_bad_row():
    iv = {"kind": "coach", "code": "calm_and_brief", "source": "supervisor", "turn": None, "at": "2026-12-08T10:00:02Z"}
    out = assembled({"items": [{"at": "2026-12-08T10:00:02Z", "action": "coach", "outcome": "refused", "turn": 1}],
                     "observers": {"signals": [SIGNAL, {**SIGNAL, "name": "mystery"},
                                               {**SIGNAL, "seq": 8, "reason": "card 4111 1111 1111 1111"}],
                                   "interventions": [iv, {**iv, "kind": "end"}]}})
    assert out["signals"][0] == SIGNAL and [s["seq"] for s in out["signals"]] == [7, 8]
    assert "4111" not in out["signals"][1]["reason"]
    assert out["interventions"] == [iv]
    assert out["turns"][0]["decisions"][0]["turn"] == 1


def test_without_call_states_read_the_story_rows_are_unknown_not_empty():
    for found in (None, {"items": []}):
        out = assembled(found)
        assert out["signals"] is None and out["interventions"] is None


def test_a_long_call_keeps_its_newest_signals_and_interventions_oldest_first():
    from synapse.console.explain_api import INTERVENTION_MAX, SIGNAL_MAX
    signals = [{**SIGNAL, "seq": n} for n in range(SIGNAL_MAX + 50)]
    ivs = [{"kind": "coach", "code": None, "source": "observer", "turn": n, "at": "2026-12-08T10:00:02Z"} for n in range(INTERVENTION_MAX + 5)]
    out = assembled({"items": [], "observers": {"signals": signals, "interventions": ivs}})
    assert [s["seq"] for s in out["signals"]] == list(range(50, SIGNAL_MAX + 50))
    assert [i["turn"] for i in out["interventions"]] == list(range(5, INTERVENTION_MAX + 5))


def test_a_persons_lines_sit_in_the_turn_they_came_before_named_and_one_after_the_last_reply_keeps_a_turn():
    call = {"state": "live", "transcript": [
        {"seq": 2, "who": "agent", "text": "Hello.", "at": "2026-12-08T10:00:05Z"},
        {"seq": 3, "who": "person", "text": "Hi, this is Ann.", "at": "2026-12-08T10:00:06Z", "person": "ann"},
        {"seq": 4, "who": "agent", "text": "Back with you.", "at": "2026-12-08T10:00:09Z"},
        {"seq": 5, "who": "person", "text": "One more thing.", "at": "2026-12-08T10:00:10Z", "person": "ann"}]}
    out = assemble("c" * 32, {"call": call, "decisions": {"items": []}, "worker": {"state": "ok", "items": [], "engine": None}, "cost": None})
    assert [(t["seq"], t["people"], t["heard"]) for t in out["turns"]] == [
        (2, [], []), (4, [{"seq": 3, "by": "ann", "by_kind": "person"}], []), (None, [{"seq": 5, "by": "ann", "by_kind": "person"}], [])]
