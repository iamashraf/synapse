"""Parity through call-state's real routes: for every shipped line, the same scripted worker events and clock give the same
answers, positions, traces, flow audit rows and call.step events on the machine and on the graph engine. Postgres only
(the graph engine needs it): the machine runs on the same database, in the same test, before the graph."""
import json
import os
import random

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("langgraph.checkpoint.postgres")

import statedb
from flow_registry_fixtures import committed_flows
from statedb import open_db
from synapse.callstate import store as store_mod
from synapse.callstate.app import create_app
from synapse.callstate.flowstate import worker_deliverable
from synapse.flow import store as flow_store

ORIGIN = "http://127.0.0.1:8800"
LINES = sorted(json.loads((flow_store.FLOWS_ROOT / "entrypoints.json").read_text())["lines"])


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


def drive(tmp_path, line, engine, monkeypatch):
    """One call on `line`: 30 scripted moves (worker events from the step's own edges, the clock past a timeout)."""
    if engine == "graph":
        monkeypatch.setenv("FLOW_EXEC", "graph")
    else:
        monkeypatch.delenv("FLOW_EXEC", raising=False)
    clk, out = Clock(), []
    audit = tmp_path / f"{engine}.jsonl"
    app = create_app(dispatcher=Dispatcher(), audit_path=str(audit), clock=clk, flows_root=committed_flows(tmp_path / engine))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    r = c.post("/calls", json={"line": line})
    assert r.status_code == 200, r.text
    cid = r.json()["call_id"]
    w = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=w).status_code == 200
    rng = random.Random(line)
    for _ in range(30):
        p = c.get(f"/calls/{cid}/flow", headers=w).json()
        out.append(("at", p["step"], p["seq"], p["type"]))
        g = c.get(f"/calls/{cid}/flow/graph", headers=w).json()["graph"]
        events = sorted(e["event"] for e in g["edges"] if e["from"] == p["step"] and worker_deliverable(e["event"]))
        if not events:
            break
        ev = rng.choice(events)
        if ev == "timeout":
            clk.t += 4000
        r = c.post(f"/calls/{cid}/flow/event", json={"event": ev, "from_step": p["step"], "seq": p["seq"]}, headers=w)
        body = r.json()
        out.append((ev, r.status_code, body.get("step"), body.get("seq"), body.get("detail")))
    part = app.state.calls[cid]["flow"]
    trace = [(t["step"], t["event"]) for t in part["trace"]]
    rows = [(a["action"], a["outcome"], a.get("reason"), a.get("step")) for a in map(json.loads, audit.read_text().splitlines())
            if a.get("call_id") == cid and a["action"] == "flow"]
    with open_db() as db:
        steps = [json.loads(d) if isinstance(d, str) else d for (d,) in db.execute(
            "SELECT data FROM call_events WHERE call_id=? AND kind='call.step' ORDER BY seq", (cid,)).fetchall()]
        deltas = db.execute("SELECT count(*) FROM call_events WHERE call_id=? AND kind='call.delta'", (cid,)).fetchone()[0]
    store_mod.close_all()
    statedb.fresh()
    return {"moves": out, "trace": trace, "audit": rows, "steps": steps, "exec": part.get("exec")}, deltas


@pytest.mark.parametrize("line", LINES)
def test_a_line_moves_the_same_on_the_machine_and_on_the_graph(tmp_path, monkeypatch, line):
    machine, none = drive(tmp_path, line, "machine", monkeypatch)
    graph, deltas = drive(tmp_path, line, "graph", monkeypatch)
    assert (machine.pop("exec"), graph.pop("exec"), none) == (None, "graph", 0)
    assert deltas > 0  # the graph really ran
    assert graph == machine
