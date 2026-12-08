"""tool-check: call-state decides every http tool call from the call's pin, step and tier, and names the customer itself."""
import pytest
from fastapi.testclient import TestClient

from session_harness import lost_card_harness
from synapse.callstate import flowstate
from tests.peer import Peer

URL = "http://localhost:8800"

HTTP = {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/profile", "result": [{"name": "name", "type": "string"}]}
ADDRESS = {"name": "address", "type": "string", "max_length": 100}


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

    def check(tool="crm_profile", version="v001", client=c, pending=""):
        r = client.get(f"/calls/{h.call_id}/tool-check", params={"tool": tool, "version": version, "pending": pending})
        return r.status_code, r.json()

    check.call, check.rec, check.step, check.h = call, rec, step, h
    return check


def test_allowed_with_the_customer_from_call_state_and_counted(w):
    assert w() == (200, {"ok": True, "customer": "C1001", "pending": None, "spec": HTTP, "backend": "http"})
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


def write_body(tier="voice_verified"):
    b = body(method="PUT", tier=tier)
    b["http"] = {**b["http"], "path": "/customers/{customer_id}/delivery/address", "params": [ADDRESS],
                 "read_back": "I will change the address to {address}."}
    return b


@pytest.fixture
def wr(w):
    w.rec["tools"]["crm_profile"] = write_body()
    client = w.h._real_client

    def run(coro):
        return w.h.runner.run(coro)
    w.ask = lambda args={"address": "1 New Street"}, version="v001": run(client.tool_write("crm_profile", version, args))
    w.yes = lambda pending: run(client.tool_confirm(pending))
    return w


def test_a_confirmed_write_runs_its_stored_arguments_once(wr):
    pending = wr.ask()["pending"]
    assert wr(pending=pending) == (403, {"detail": "not confirmed"})  # no yes, no write
    assert wr.yes(pending) == {"confirmed": True}
    status, out = wr(pending=pending)
    assert status == 200 and out["pending"] == {"address": "1 New Street"} and out["customer"] == "C1001"
    assert wr(pending=pending) == (403, {"detail": "not confirmed"})  # single use
    assert wr.yes(pending) == {"refused": "no pending write"}


def test_a_new_ask_replaces_the_confirmed_one(wr):
    first = wr.ask()["pending"]
    wr.yes(first)
    second = wr.ask({"address": "2 Other Road"})["pending"]
    assert wr(pending=first) == (403, {"detail": "not confirmed"})
    assert wr(pending=second) == (403, {"detail": "not confirmed"})


def test_the_yes_expires(wr, monkeypatch):
    import time
    pending = wr.ask()["pending"]
    wr.yes(pending)
    later = time.monotonic() + 121
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert wr(pending=pending) == (403, {"detail": "not confirmed"})


def test_a_write_is_checked_when_asked(wr):
    assert wr.ask({"address": "x" * 101}) == {"refused": "bad arguments"}
    assert wr.ask({"address": "1 New Street", "customer_id": "C2001"}) == {"refused": "bad arguments"}
    assert wr.ask(version="v002") == {"refused": "wrong version"}


def test_a_read_is_never_a_pending_write(wr):
    wr.rec["tools"]["crm_profile"] = body()
    assert wr.ask({}) == {"refused": "not available"}


def test_a_strong_tool_refuses_a_voice_caller_even_with_the_demo_switch(wr, monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", "1")
    wr.rec["tools"]["crm_profile"] = write_body(tier="strong_verified")
    wr.call["record"].tier = "voice_verified"
    assert wr.ask() == {"refused": "tier too low"}


def test_the_cap_counts_at_check_time_only(wr):
    wr.rec["tools"]["crm_profile"] = {**write_body(), "config": {"min_tier": "voice_verified", "max_calls": 1}}
    pending = wr.ask()["pending"]
    wr.yes(pending)
    assert wr(pending=pending)[0] == 200
    assert wr.ask() == {"refused": "call cap reached"}


def test_the_mcp_server_records_a_tool_event_with_no_values(w):
    c = TestClient(Peer(w.h.app, "mcp"), base_url=URL)
    r = c.post(f"/calls/{w.h.call_id}/tool-event", json={"tool": "crm_profile", "version": "v001", "outcome": "ok", "latency_ms": 42})
    assert r.status_code == 204
    row = [r for r in w.h.audit() if r["action"] == "tool.event"][-1]
    assert (row["reason"], row["tool_version"], row["tool_outcome"], row["latency_ms"]) == ("crm_profile", "v001", "ok", 42)
    agent = TestClient(Peer(w.h.app, "agent"), base_url=URL)
    assert agent.post(f"/calls/{w.h.call_id}/tool-event", json={"tool": "crm_profile", "version": "v001", "outcome": "ok",
                                                                 "latency_ms": 1}).status_code == 403


def test_only_the_mcp_identity_may_ask(w):
    assert w(client=TestClient(w.h.app, base_url=URL))[0] == 403
    assert w(client=TestClient(Peer(w.h.app, "agent"), base_url=URL))[0] == 403


def test_an_unknown_call_is_404(w):
    assert TestClient(Peer(w.h.app, "mcp"), base_url=URL).get("/calls/nope/tool-check", params={"tool": "a", "version": "v001"}).status_code == 404
