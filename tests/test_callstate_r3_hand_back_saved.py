"""callstate-3:M4: a hand-back that committed answers 200 with disposition_saved false when the wrap-up save then fails."""
from synapse.escalation.store import EscalationUnavailable
from test_hitl_takeover import cs, hand_back, take  # noqa: F401
from test_reviews import at_replace


def test_a_failed_wrapup_save_after_a_committed_hand_back_is_still_a_200(cs, monkeypatch):
    app, c = cs
    cid = at_replace(app, c)["call_id"]
    eid = take(app, cid).json()["eid"]
    eng = app.state.escalation
    eng.media_ok(cid)

    def down(user, disposition):
        raise EscalationUnavailable()
    monkeypatch.setattr(eng, "wrapup_saved", down)
    r = hand_back(app, eid)
    assert r.status_code == 200, r.text
    assert r.json() == {"eid": eid, "state": "returned", "presence": None, "disposition": "resolved", "disposition_saved": False}
    assert eng.mode(cid) == "active"  # the call is back with the assistant
