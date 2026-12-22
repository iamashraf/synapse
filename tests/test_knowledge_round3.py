"""Round 3 knowledge items: the server stamps answer time, bad settings keys stop startup,
and /search waits on call state without holding a pool thread."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse.redteam.ground_fakes import knowledge_app
from synapse.knowledge.callstate_client import HttpCallState
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.settings import load_settings
from test_answerlog import rec


def test_the_server_stamps_created_at(tmp_path):
    class State:
        def get_state(self, call_id, token, caller_sid=""):
            return {"state": "verified"}
    log = AnswerLog(tmp_path / "a.db")
    c = TestClient(knowledge_app(tmp_path, callstate=State(), answer_log=log))
    body = rec(created_at="2020-01-01T00:00:00+00:00").model_dump(mode="json")
    assert c.post("/answers", content=json.dumps(body), headers={"Authorization": "Bearer tok", "Content-Type": "application/json"}).json() == {"stored": True}
    assert log.list()[0]["created_at"] > "2026"   # the worker said 2020


def test_settings_with_a_bad_agent_key_stop_startup(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"Accounts Agent": {"top_k": 2}}))
    with pytest.raises(ValueError):
        load_settings(f)
    f.write_text(json.dumps({"accounts_agent": {"top_k": 2}}))
    assert load_settings(f)["accounts_agent"].top_k == 2


def test_aget_state_retries_without_a_thread():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={"state": "verified"})
    cs = HttpCallState("http://callstate", transport=httpx.MockTransport(handler), atransport=httpx.MockTransport(handler))
    assert asyncio.run(cs.aget_state("v", "tok")) == {"state": "verified"} and len(calls) == 2
    with pytest.raises(PermissionError):
        cs2 = HttpCallState("http://callstate", transport=httpx.MockTransport(lambda r: httpx.Response(403)),
                            atransport=httpx.MockTransport(lambda r: httpx.Response(403)))
        asyncio.run(cs2.aget_state("v", "tok"))
