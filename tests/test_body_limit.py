"""Every service refuses an oversized body with 413 before parsing it, with or without a Content-Length."""
import json

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import MAX_BODY as CALLSTATE_MAX, create_app as callstate_app
from synapse.memory.app import MAX_BODY as MEMORY_MAX, MAX_TEXT, create_app as memory_app

ORIGIN = "http://127.0.0.1:8800"
JSON = {"content-type": "application/json"}


class NoDispatch:
    def dispatch(self, agent_name, room, metadata):
        pass


class FakeCallState:
    def get_state(self, call_id, token, caller_sid=""):
        return {"state": "verified", "customer_id": "C1001"}


@pytest.fixture(params=["callstate", "memory"])
def target(request, tmp_path):
    """(client, path, headers, cap, largest legitimate body)"""
    if request.param == "callstate":
        app = callstate_app(dispatcher=NoDispatch(), audit_path=str(tmp_path / "a.jsonl"))
        c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        call = c.post("/calls").json()
        c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"},
               headers={"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"})  # verify needs a recorded participant
        ok = json.dumps({"customer_id": "C" * 64, "pin": "1" * 64, "card_last4": "1" * 16}).encode()
        return c, f"/calls/{call['call_id']}/verify", {**JSON, "X-Keypad-Token": call["keypad_token"]}, CALLSTATE_MAX, ok
    c = TestClient(memory_app(FakeCallState(), str(tmp_path / "m.db")))
    ok = json.dumps({"kind": "transcript", "text": "é" * MAX_TEXT}, ensure_ascii=False).encode()
    return c, "/calls/a/memory", {**JSON, "Authorization": "Bearer tok"}, MEMORY_MAX, ok


def test_oversized_content_length_is_413(target):
    c, path, headers, cap, _ = target
    r = c.post(path, content=b" " * (cap + 1), headers=headers)
    assert r.status_code == 413 and r.json() == {"detail": "request body too large"}


def test_oversized_chunked_body_is_413(target):
    c, path, headers, cap, _ = target

    def chunks():
        for _ in range(cap // 1000 + 2):
            yield b" " * 1000
    r = c.post(path, content=chunks(), headers=headers)  # a generator has no Content-Length
    assert r.status_code == 413


def test_the_largest_legitimate_body_is_accepted(target):
    c, path, headers, cap, ok = target
    assert len(ok) <= cap
    r = c.post(path, content=ok, headers=headers)
    assert r.status_code in (200, 401), r.text  # past the limit and the validation; the PIN is wrong, so 401 for call state


def test_a_long_field_is_422(target):
    c, path, headers, cap, _ = target
    body = {"customer_id": "C" * 65, "pin": "1", "card_last4": "1"} if "verify" in path else {"kind": "summary", "text": "x" * (MAX_TEXT + 1)}
    assert c.post(path, json=body, headers=headers).status_code == 422
