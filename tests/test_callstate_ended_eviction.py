import time

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


@pytest.fixture
def c(tmp_path):
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"))
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def _ended_call(c):
    call = c.post("/calls").json()
    cid = call["call_id"]
    wt = c.app.state.calls[cid]["worker_token"]
    r = c.post(f"/calls/{cid}/closed", headers={"Authorization": f"Bearer {wt}"})
    assert r.status_code == 200 and c.app.state.calls[cid]["state"] == "ended"
    return cid


def test_ended_call_leaves_memory_after_ttl_but_not_before(c):
    young, old = _ended_call(c), _ended_call(c)
    c.app.state.calls[old]["ended_at"] = time.time() - 100000  # past CALLER_ENDED_TOKEN_SECONDS
    c.post("/calls")  # reap runs on every call start
    assert young in c.app.state.calls and young in c.app.state.vers
    assert old not in c.app.state.calls and old not in c.app.state.vers


def test_eviction_resolves_a_held_commit_so_no_suspect_entry_outlives_its_call(c):
    old = _ended_call(c)
    st = c.app.state
    st.calls[old]["ended_at"] = time.time() - 100000
    st.suspect[old] = (st.calls[old], st.vers[old])  # a lost commit reply, not landed
    c.post("/calls")
    assert old not in st.calls and old not in st.suspect
