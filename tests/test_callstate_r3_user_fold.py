"""A person is one staff id at call-state: a login name, in any case, is refused at the door and never becomes a second person."""
import pytest

from test_staff_escalation import w  # noqa: F401


@pytest.mark.parametrize("who", ["Ann", "ann", "Agent-0001", "AGENT-0001", "agent-1", "agent-0001 ", "caller-x"])
def test_only_the_exact_staff_id_is_a_person(w, who):
    w.ready("agent-0001")
    r = w.c.put("/staff/presence", json={"state": "not_ready", "reason": "meal"}, headers=w.h(who))
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"
    eng = w.app.state.escalation
    assert eng.store.presence("agent-0001").state == "ready" and eng.store.presence(who) is None


def test_a_sender_still_using_the_login_name_header_fails_closed(w):
    w.ready("agent-0001")
    old = {"X-Staff-Token": w.h()["X-Staff-Token"], "X-Staff-User": "ann"}
    for method, path in (("put", "/staff/presence"), ("post", "/staff/heartbeat"), ("get", "/staff/escalations/offers")):
        r = getattr(w.c, method)(path, headers=old)
        assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request", path
