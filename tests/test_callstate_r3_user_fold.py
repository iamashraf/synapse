"""callstate-3:L12: the staff user is lower-cased once at the door, so one person is one person."""
from test_staff_escalation import w  # noqa: F401


def test_mixed_case_headers_are_one_staff_member(w):
    w.ready("ann")
    r = w.c.put("/staff/presence", json={"state": "not_ready", "reason": "meal"}, headers=w.h("Ann"))
    assert r.status_code == 200, r.text
    eng = w.app.state.escalation
    assert eng.store.presence("ann").state == "not_ready" and eng.store.presence("Ann") is None
