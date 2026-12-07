"""B2.1: FLOW_EXEC=graph runs a call's flow through its compiled LangGraph graph inside call-state's routes, on Postgres:
the engine is pinned at start, `set` and `when` take effect, a call step hands the call to the next flow on a new thread
with its keys, a restart resumes, a graph fault rolls everything back and goes to a person, and a graph-only flow never
starts with the engine off. Postgres only (SQLite refuses the engine at start)."""
import json
import os

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("langgraph.checkpoint.postgres")

from graph_flows import graph_flows
from statedb import open_db
from synapse.callstate import graphexec, graphhost
from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def postgres_only(state_db):
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the graph engine runs on Postgres only")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_EXEC", "graph")
    root = graph_flows(tmp_path)
    clk = Clock()

    def boot():
        app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk, flows_root=root)
        return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    return boot, clk, tmp_path


def w(call, sid="PA_first"):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": sid}


def url(call, tail=""):
    return f"/calls/{call['call_id']}{tail}"


def new(c, line="graph"):
    r = c.post("/calls", json={"line": line})
    assert r.status_code == 200, r.text
    call = r.json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    assert c.post(url(call, "/caller_joined"), json={"sid": "PA_first"}, headers=w(call)).status_code == 200
    r = c.post(url(call, "/verify"), json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
               headers={"X-Keypad-Token": call["keypad_token"]})
    assert r.status_code == 200
    return call


def rejoin(c, call):  # a restarted call-state keeps the worker token's hash only: a new token for the test's worker
    call["worker_token"] = c.app.state.calls[call["call_id"]].get("worker_token") or call["worker_token"]
    return call


def part(c, call):
    return c.app.state.calls[call["call_id"]]["flow"]


def pos(c, call):
    r = c.get(url(call, "/flow"), headers=w(call))
    assert r.status_code == 200, r.text
    return r.json()


def event(c, call, ev):
    p = pos(c, call)
    return c.post(url(call, "/flow/event"), json={"event": ev, "from_step": p["step"], "seq": p["seq"]}, headers=w(call))


def to_lost_card(c, call):
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call)).status_code == 200
    assert c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=w(call)).status_code == 200


def deltas(call_id):
    with open_db() as db:
        return [json.loads(d) if isinstance(d, str) else d for (d,) in db.execute(
            "SELECT data FROM call_events WHERE call_id = ? AND kind = 'call.delta' ORDER BY seq", (call_id,)).fetchall()]


def checkpoints(call_id):
    with open_db() as db:
        return db.execute("SELECT count(*) FROM checkpoints WHERE thread_id = ? OR thread_id LIKE ?",
                          (call_id, call_id + "/%")).fetchone()[0]


def test_a_call_on_a_graph_line_is_pinned_to_the_graph_and_its_thread_starts_in_the_same_transaction(env):
    boot, _, _ = env
    c = boot()
    call = new(c)
    p = part(c, call)
    assert (p["exec"], p["lg"], p["vars"]) == ("graph", {"thread": call["call_id"], "hops": []}, {"card_kind": "debit", "tries": 0})
    assert pos(c, call)["exec"] == "graph" and pos(c, call)["step"] == "front"
    rows = deltas(call["call_id"])
    assert rows[0]["node"] == "__init__" and rows[0]["delta"]["v__tries"] == 0
    assert [(r["node"], r["status"]) for r in rows[1:]] == [("front__enter", "done"), ("front__wait", "waiting")]
    assert checkpoints(call["call_id"]) >= 1


def test_set_when_and_call_take_effect_and_the_call_hands_off_on_a_new_thread(env):
    boot, clk, _ = env
    c = boot()
    call = new(c)
    to_lost_card(c, call)
    assert part(c, call)["vars"] == {"card_kind": "debit", "tries": 1}  # set on handoff_lost_card (add reducer)
    r = c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    assert r.status_code == 200 and r.json()["flow"]["step"] == "freeze_confirm"
    assert event(c, call, "no").json()["step"] == "lost_card"
    assert part(c, call)["vars"] == {"card_kind": "credit", "tries": 2}  # set on no: an enum write and a second add
    clk.t += 4000
    r = c.get(url(call, "/flow"), headers=w(call))  # the lazy expiry takes the timeout: `when` card_kind=credit routes to
    assert r.status_code == 200, r.text            # the call step, which hands the call on
    p = part(c, call)
    assert (p["name"], p["version"], p["pos"]["step"]) == ("graph_target", "v001", "front")
    assert p["lg"]["thread"] == call["call_id"] + "/1" and p["lg"]["hops"][0]["flow"] == "graph_line"
    assert p["vars"] == {"card_kind": "credit", "tries": 2}  # carried
    assert [t["step"] for t in p["trace"]][-3:] == ["lost_card", "handover", "front"]
    assert r.json()["flow"] == "graph_target" and r.json()["seq"] == p["pos"]["transitions"]
    clk.t += 4000
    assert pos(c, call)["step"] == "bye"  # the target's own set and edge run on the new thread
    assert part(c, call)["vars"]["tries"] == 3


def test_a_restart_in_the_middle_resumes_from_the_stored_thread(env):
    boot, clk, _ = env
    c = boot()
    call = new(c)
    to_lost_card(c, call)
    c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    before = checkpoints(call["call_id"])
    from synapse.callstate import store
    store.close_all()  # the process is gone; its cache with it
    c = boot()
    rejoin(c, call)
    assert pos(c, call)["step"] == "freeze_confirm"
    assert event(c, call, "no").json()["step"] == "lost_card"
    assert part(c, call)["vars"] == {"card_kind": "credit", "tries": 2}
    assert checkpoints(call["call_id"]) > before
    assert "__resync__" not in [r["node"] for r in deltas(call["call_id"])]  # the head was resumed, not rebuilt


def test_a_stale_redelivered_event_writes_nothing(env):
    boot, _, _ = env
    c = boot()
    call = new(c)
    p = pos(c, call)
    to_lost_card(c, call)
    n, rows = checkpoints(call["call_id"]), len(deltas(call["call_id"]))
    r = c.post(url(call, "/flow/event"), json={"event": "timeout", "from_step": p["step"], "seq": p["seq"]}, headers=w(call))
    assert r.status_code == 409
    assert (checkpoints(call["call_id"]), len(deltas(call["call_id"]))) == (n, rows)


def test_a_graph_fault_rolls_the_move_back_and_goes_to_a_person(env, monkeypatch):
    boot, _, tmp = env
    c = boot()
    call = new(c)
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call)).status_code == 200
    n, rows, before = checkpoints(call["call_id"]), len(deltas(call["call_id"])), json.dumps(part(c, call), sort_keys=True)

    def broken(*a, **k):
        raise RuntimeError("a node failed")
    monkeypatch.setattr(graphhost, "dispatch", broken)
    r = c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=w(call))
    assert (r.status_code, r.json()["detail"]) == (503, "flow fault")
    assert json.dumps(part(c, call), sort_keys=True) == before
    assert (checkpoints(call["call_id"]), len(deltas(call["call_id"]))) == (n, rows)
    audit = [json.loads(x) for x in (tmp / "audit.jsonl").read_text().splitlines()]
    assert ("flow", "refused", "graph_failed") in [(a["action"], a["outcome"], a.get("reason")) for a in audit]
    monkeypatch.undo()
    monkeypatch.setenv("FLOW_EXEC", "graph")  # nothing of the failed move stayed: the same move now works
    assert c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=w(call)).status_code == 200
    assert pos(c, call)["step"] == "lost_card"


def test_a_position_moved_without_the_graph_is_rebuilt_before_the_next_move(env):
    boot, clk, _ = env
    c = boot()
    call = new(c)
    to_lost_card(c, call)
    c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    # a restart drops the caller's yes; unconfirm moves the stored position without the graph (as an escalation resume does)
    with c.app.state.lock:
        p = c.app.state.calls[call["call_id"]]["flow"]
        p["pos"]["step"] = "lost_card"
    assert event(c, call, "confirm_request_freeze").status_code == 403  # call-state's own event: never a worker's
    r = c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    assert r.status_code == 200 and r.json()["flow"]["step"] == "freeze_confirm"
    assert "__resync__" in [d["node"] for d in deltas(call["call_id"])]


def test_a_graph_only_flow_never_starts_with_the_engine_off(env, monkeypatch):
    boot, _, _ = env
    monkeypatch.delenv("FLOW_EXEC")
    c = boot()
    r = c.post("/calls", json={"line": "graph"})
    assert (r.status_code, r.json()["detail"]) == (503, "line unavailable")
    call = c.post("/calls", json={"line": "main"})  # a v1 flow still runs, on the machine
    assert call.status_code == 200 and "exec" not in c.app.state.calls[call.json()["call_id"]]["flow"]


def test_a_graph_move_outside_a_transaction_is_refused():
    with pytest.raises(graphexec.GraphFault) as e:
        graphexec.enter({"exec": "graph"}, "timeout", 0.0, 0.0, lambda o, r: None)
    assert e.value.reason == "no_transaction"


def test_sqlite_refuses_the_graph_engine_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_EXEC", "graph")
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    with pytest.raises(RuntimeError, match="STORE_BACKEND=postgres"):
        create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "a.jsonl"), flows_root=graph_flows(tmp_path))
