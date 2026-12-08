"""tool-check: call-state decides every http tool call from the call's pin, step and tier, and names the customer itself."""
import pytest
from fastapi.testclient import TestClient

from session_harness import lost_card_harness
from synapse.callstate import flowstate
from tests.peer import Peer

URL = "http://localhost:8800"

HTTP = {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/profile", "result": [{"name": "name", "type": "string"}]}


def body(method="GET", tier="voice_verified", cap=3):
    return {"name": "crm_profile", "impl": "crm_profile", "backend": "http", "title": "Profile",
            "config": {"min_tier": tier, "max_calls": cap}, "http": {**HTTP, "method": method}}


@pytest.fixture
def w(tmp_path, monkeypatch):
    h = lost_card_harness(tmp_path)
    call = h.app.state.calls[h.call_id]
    rec = call["flow"]["studio"]["agents"][call["record"].active]
    rec["tools"]["crm_profile"] = body()
    rec.setdefault("tool_versions", {})["crm_profile"] = "v001"
    real = flowstate.step_info
    step = {"tools": ["crm_profile"]}
    monkeypatch.setattr(flowstate, "step_info", lambda p: {**real(p), "type": "agent", **step})
    c = TestClient(Peer(h.app, "mcp"), base_url=URL)

    def check(tool="crm_profile", version="v001", client=c):
        r = client.get(f"/calls/{h.call_id}/tool-check", params={"tool": tool, "version": version})
        return r.status_code, r.json()

    check.call, check.rec, check.step, check.h = call, rec, step, h
    return check


def test_allowed_with_the_customer_from_call_state_and_counted(w):
    assert w() == (200, {"ok": True, "customer": "C1001", "pending": None})
    assert w.h.app.state.calls[w.h.call_id]["tool_calls"]["crm_profile"] == 1


def test_a_tool_not_in_the_pin_is_refused(w):
    assert w("crm_tickets") == (403, {"detail": "not granted"})


def test_another_version_is_refused(w):
    assert w(version="v002") == (403, {"detail": "wrong version"})


def test_a_tool_not_in_the_step_is_refused(w):
    w.step["tools"] = []
    assert w() == (403, {"detail": "not in step"})


def test_a_low_tier_is_refused(w):
    w.call["record"].tier = "unverified"
    assert w() == (403, {"detail": "tier too low"})


def test_no_verified_customer_is_refused(w):
    w.call["state"] = "open"
    assert w() == (403, {"detail": "caller not verified"})


def test_the_cap_is_per_call(w):
    w.rec["tools"]["crm_profile"] = body(cap=1)
    assert w()[0] == 200
    assert w() == (403, {"detail": "call cap reached"})


def test_a_write_with_no_confirmed_pending_write_is_refused(w):
    w.rec["tools"]["crm_profile"] = body(method="POST")
    assert w() == (403, {"detail": "not confirmed"})


def test_only_the_mcp_identity_may_ask(w):
    assert w(client=TestClient(w.h.app, base_url=URL))[0] == 403
    assert w(client=TestClient(Peer(w.h.app, "agent"), base_url=URL))[0] == 403


def test_an_unknown_call_is_404(w):
    assert TestClient(Peer(w.h.app, "mcp"), base_url=URL).get("/calls/nope/tool-check", params={"tool": "a", "version": "v001"}).status_code == 404
