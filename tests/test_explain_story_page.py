"""What the call story page reads from call-state's explain: every observer signal with its history, the interventions
that landed (durable table) and the turn a coach or intervention audit row was on."""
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
