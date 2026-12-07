"""The end-to-end proof of lane B2b: a schema-2 flow using state, set, when and a call step is published through the gate,
run through call-state's own routes on Postgres with FLOW_EXEC=graph, call-state is restarted in the middle (the process's
cache is gone, the store stays), the call resumes from its stored thread, and the call.delta timeline is printed. Run with
-s to see it."""
import os

import pytest

pytest.importorskip("langgraph.checkpoint.postgres")

from test_callstate_graph_engine import Clock, ORIGIN, Dispatcher, checkpoints, deltas, event, part, pos, url, w  # noqa: F401
from graph_flows import graph_flows
from synapse.callstate import graphexec, store as store_mod
from synapse.callstate.app import create_app


@pytest.fixture(autouse=True)
def postgres_only(state_db):
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the graph engine runs on Postgres only")


def test_publish_run_restart_resume_and_print_the_timeline(tmp_path, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("FLOW_EXEC", "graph")
    root = graph_flows(tmp_path)  # published through store.publish, so the gate compiled and checked both flows
    clk = Clock()

    def boot():
        app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk, flows_root=root,
                         memory_delete=lambda customer_id: 0)
        return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    c = boot()
    call = c.post("/calls", json={"line": "graph"}).json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    cid = call["call_id"]
    h = {**w(call), "X-Synapse-Model": "claude-haiku-5-5"}
    assert c.post(url(call, "/caller_joined"), json={"sid": "PA_first"}, headers=h).status_code == 200
    assert c.post(url(call, "/verify"), json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                  headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=h).status_code == 200  # set: tries +1
    assert c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=h).status_code == 200
    r = c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=h)
    assert r.json()["flow"]["step"] == "freeze_confirm"

    store_mod.close_all()  # restart in the middle: the caller is waiting at the confirm step
    c = boot()
    assert pos(c, call)["step"] == "freeze_confirm"
    p = pos(c, call)
    r = c.post(url(call, "/flow/event"), json={"event": "no", "from_step": p["step"], "seq": p["seq"]}, headers=h)
    assert r.json()["step"] == "lost_card"  # set: card_kind credit, tries +1
    clk.t += 4000
    p = pos(c, call)  # the lazy expiry takes `timeout`: when card_kind=credit -> the call step -> graph_target on <call>/1
    assert (p["flow"], p["step"]) == ("graph_target", "front")
    assert part(c, call)["vars"] == {"card_kind": "credit", "tries": 2}

    tl = graphexec.timeline(c.app.state.store.conn, cid)
    nodes = [t["node"] for t in tl]
    assert "__resync__" not in nodes  # resumed from the stored thread, not rebuilt
    with capsys.disabled():
        print(f"\ncall.delta timeline of call {cid[:8]}… (restart after freeze_confirm__enter)")
        print(f"{'thread':<8} {'node':<22} {'event':<20} {'by':<10} {'ms':>6} {'agent':<10} {'tool':<15} delta -> state(v__)")
        for t in tl:
            v = {k[3:]: x for k, x in t["state"].items() if k.startswith("v__")}
            d = {k: x for k, x in t["delta"].items() if k != "seq"}
            print(f"{t['thread'][-2:] if '/' in t['thread'] else 'root':<8} {t['node']:<22} {str(t.get('event') or ''):<20} "
                  f"{t.get('by', {}).get('kind', ''):<10} {t.get('duration_ms', 0) or 0:>6.2f} {str(t.get('agent') or ''):<10} "
                  f"{str(t.get('tool') or ''):<15} {d} -> {v}" + (f"  prompt={t['prompt']['prompt_version']} model={t.get('model')}"
                                                              if t.get("prompt") else ""))
