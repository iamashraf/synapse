"""The desk's chat history across the call-state -> console boundary: REAL call-state accept, restore (mine) and take-over bodies
go through the REAL console routes, and the result is the committed capture the web parsers read (gatewayShapes.test.ts).
call-state names the assistant's lines `assistant` (its chat stream's word); the desk reads the transcript's words: caller,
agent, person. A fixture that guessed the console's answer once hid that the desk could not accept a chat."""
import json
from pathlib import Path

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState
from tests.test_flow_person_line import chat_to_accept, post_line
from tests.test_staff_take_over import take

CAPTURE = Path(__file__).parents[1] / "synapse/console/web/src/api/gatewayShapes/desk-chat.json"
EID, CID = "e" * 12, "c" * 32


def call_state_bodies(tmp_path, monkeypatch):
    """call-state's own answers for one chat: ann accepts it, restores her desk, then sue takes it over."""
    monkeypatch.delenv("LIVEKIT_WS_URL", raising=False)  # the capture stays the same on a shell that sets it
    w, cid, offers = chat_to_accept(tmp_path, monkeypatch, "chat")
    eid = offers[0]["eid"]
    accept = w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    post_line(w, cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}, 3, "person", "Hi, I can help")  # the worker writes the person's turn
    mine = w.c.get("/staff/escalations/mine", headers=w.h())
    taken = take(w, cid)
    assert [r.status_code for r in (accept, mine, taken)] == [200, 200, 200], [accept.text, mine.text, taken.text]
    return cid, {"accept": accept.json(), "mine": mine.json(), "take_over": taken.json()}


def console_bodies(tmp_path, monkeypatch) -> dict:
    cid, upstream = call_state_bodies(tmp_path / "cs", monkeypatch)
    assert {l["role"] for l in upstream["accept"]["history"]} == {"caller", "assistant"}  # call-state's words, unchanged on its side
    eid = upstream["accept"]["eid"]
    answer = {"/accept": upstream["accept"], "/mine": upstream["mine"], "/take_over": upstream["take_over"]}
    handler = lambda req: httpx.Response(200, json=next(v for k, v in answer.items() if req.url.path.endswith(k)))  # noqa: E731
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(handler))
    (tmp_path / "con").mkdir()
    env = Env(tmp_path / "con", calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    a, s = env.agent, env.sup
    out = {"accept": a.post(f"/api/agent/escalations/{eid}/accept", headers=a.h),
           "mine": a.get("/api/agent/escalations/mine"),
           "take_over": s.post(f"/api/calls/{cid}/take-over", headers=s.h)}
    assert {k: r.status_code for k, r in out.items()} == {k: 200 for k in out}, {k: r.text for k, r in out.items()}
    text = json.dumps({k: r.json() for k, r in out.items()}, indent=2, sort_keys=True)
    return json.loads(text.replace(eid, EID).replace(cid, CID))  # random ids; the clock is World's fixed one


def test_the_desk_chat_bodies_answer_as_the_committed_capture(tmp_path, monkeypatch):
    got = console_bodies(tmp_path, monkeypatch)
    assert [l["role"] for l in got["accept"]["history"]] == ["caller", "agent", "caller"]
    assert [l["role"] for l in got["mine"]["open"]["history"]] == ["caller", "agent", "caller", "person"]
    assert got["mine"]["open"]["history"] == got["take_over"]["history"]
    assert got == json.loads(CAPTURE.read_text()), "regenerate the capture from console_bodies"


@pytest.mark.parametrize("line,why", [({"seq": 1, "role": "robot", "text": "x", "ts": "2026-11-28T10:00:00Z"}, "role"),
                                      ({"seq": "1", "role": "caller", "text": "x", "ts": "2026-11-28T10:00:00Z"}, "seq"),
                                      ({"seq": 1, "role": "caller", "text": 5, "ts": "2026-11-28T10:00:00Z"}, "text"),
                                      ({"seq": 1, "role": "caller", "text": "x", "ts": None}, "ts")])
def test_an_unreadable_line_is_dropped_and_counted_never_a_failed_accept(tmp_path, line, why):
    # call-state has already accepted: a 503 here would strand the chat, so the desk shows the rest and says how many are missing
    good = {"seq": 0, "role": "assistant", "text": "Hello", "ts": "2026-11-28T10:00:00Z"}
    body = {"eid": EID, "state": "live", "token": None, "room": f"call-{CID}", "identity": "agent-human-ann", "kind": "chat",
            "history": [good, line], "history_dropped": 3}
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body)))
    env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    r = env.agent.post(f"/api/agent/escalations/{EID}/accept", headers=env.agent.h)
    assert r.status_code == 200, why
    assert r.json()["history"] == [{**good, "role": "agent"}] and r.json()["history_dropped"] == 4, why
