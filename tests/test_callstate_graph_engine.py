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
        app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk, flows_root=root,
                         memory_delete=lambda customer_id: 0)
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


class Recorder:
    def __init__(self):
        self.metas = []

    def dispatch(self, agent_name, room, metadata):
        self.metas.append(json.loads(metadata))


def started_for_a_person(c, r, disp):
    """A line that cannot run still gets a call: no flow, the start fault stored, and the worker told to hand over at once."""
    assert r.status_code == 200, r.text
    call = c.app.state.calls[r.json()["call_id"]]
    assert call["flow"] is None and call["start_fault"] is True
    assert disp.metas[-1]["fault"] is True and disp.metas[-1]["call_id"] == call["id"]
    return call


def test_a_graph_only_flow_with_the_engine_off_starts_a_call_that_goes_to_a_person(env, monkeypatch, tmp_path):
    boot, _, _ = env
    monkeypatch.delenv("FLOW_EXEC")
    disp = Recorder()
    app = create_app(dispatcher=disp, audit_path=str(tmp_path / "audit.jsonl"), flows_root=graph_flows(tmp_path / "f"),
                     memory_delete=lambda customer_id: 0)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = started_for_a_person(c, c.post("/calls", json={"line": "graph"}), disp)
    rows = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert ("flow", "refused", "line unavailable", call["id"]) in [(a["action"], a["outcome"], a["reason"], a["call_id"]) for a in rows]
    ok = c.post("/calls", json={"line": "main"})  # a v1 flow still runs, on the machine
    assert ok.status_code == 200 and "exec" not in app.state.calls[ok.json()["call_id"]]["flow"]
    assert "fault" not in disp.metas[-1]
    app2 = create_app(dispatcher=disp, audit_path=str(tmp_path / "audit.jsonl"), flows_root=graph_flows(tmp_path / "f"),
                      memory_delete=lambda customer_id: 0)
    assert app2.state.calls[call["id"]]["start_fault"] is True  # a restart (and its redispatch) still hands over


def test_a_graph_that_fails_at_start_still_gives_the_caller_a_call_for_a_person(env, monkeypatch, tmp_path):
    boot, _, _ = env
    disp = Recorder()
    app = create_app(dispatcher=disp, audit_path=str(tmp_path / "audit.jsonl"), flows_root=graph_flows(tmp_path / "f"),
                     memory_delete=lambda customer_id: 0)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    def broken(*a, **k):
        raise graphexec.GraphFault("compile")
    monkeypatch.setattr(graphexec, "start", broken)
    call = started_for_a_person(c, c.post("/calls", json={"line": "graph"}), disp)
    with open_db() as db:  # the failed start's graph writes rolled back: no thread of this call
        assert db.execute("SELECT count(*) FROM checkpoints WHERE thread_id LIKE ?", (call["id"] + "%",)).fetchone()[0] == 0


def test_an_unknown_line_is_still_refused_before_a_call_exists(env):
    boot, _, _ = env
    c = boot()
    r = c.post("/calls", json={"line": "nope"})
    assert (r.status_code, r.json()["detail"]) == (503, "line unavailable")


def test_a_graph_move_outside_a_transaction_is_refused():
    with pytest.raises(graphexec.GraphFault) as e:
        graphexec.enter({"exec": "graph"}, "timeout", 0.0, 0.0, lambda o, r: None)
    assert e.value.reason == "no_transaction"


def test_sqlite_refuses_the_graph_engine_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_EXEC", "graph")
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    with pytest.raises(RuntimeError, match="STORE_BACKEND=postgres"):
        create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "a.jsonl"), flows_root=graph_flows(tmp_path))


# ---- B2.3: erasure, prune, backup


def handed_on(boot, clk):
    """A call that went through the call step: checkpoints on two threads, <call> and <call>/1."""
    c = boot()
    call = new(c)
    to_lost_card(c, call)
    c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    event(c, call, "no")
    clk.t += 4000
    assert pos(c, call)["flow"] == "graph_target"
    with open_db() as db:
        threads = {r[0] for r in db.execute("SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id LIKE ?",
                                            (call["call_id"] + "%",)).fetchall()}
    assert threads == {call["call_id"], call["call_id"] + "/1"}
    return c, call


def test_an_ended_call_keeps_its_threads_until_retention_then_every_hop_thread_goes(env):
    """Replay and rollback need the history: an ended call keeps its checkpoints; the retention sweep removes them, every
    hop thread included, once the call is past the window."""
    boot, clk, _ = env
    c, call = handed_on(boot, clk)
    assert c.post(url(call, "/end"), headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    kept = checkpoints(call["call_id"])
    assert kept > 0
    store = c.app.state.store
    with c.app.state.lock:
        assert store.ended_ids(store.call_ids(), before=0) == []  # inside the window: nothing is dropped
        store.drop_checkpoints(store.ended_ids(store.call_ids(), before=10**12))
    assert checkpoints(call["call_id"]) == 0
    with open_db() as db:
        for t in ("checkpoint_writes", "checkpoint_blobs"):
            assert db.execute(f"SELECT count(*) FROM {t} WHERE thread_id LIKE ?", (call["call_id"] + "%",)).fetchone()[0] == 0
    assert [r["node"] for r in deltas(call["call_id"])][:1] == ["__init__"]  # the timeline stays: it is the call's record


def test_a_deleted_call_takes_its_checkpoints(env):
    boot, clk, _ = env
    c, call = handed_on(boot, clk)
    store = c.app.state.store
    with c.app.state.lock, store.tx():
        store.delete_call(call["call_id"])
    assert checkpoints(call["call_id"]) == 0


def test_forget_erases_the_customers_checkpoints_and_a_live_call_goes_on(env, tmp_path):
    boot, clk, _ = env
    c, call = handed_on(boot, clk)
    other = new(c)  # another live call of the same customer, still on graph_line
    assert checkpoints(other["call_id"]) > 0
    assert c.post(url(other, "/forget/confirm"), json={"scope": "everything"}, headers=w(other)).status_code == 200
    r = c.post(url(other, "/forget"), headers=w(other))
    assert r.status_code == 200 and r.json()["done"] is True, r.text
    assert checkpoints(call["call_id"]) == checkpoints(other["call_id"]) == 0
    to_lost_card(c, other)  # the head is rebuilt from the call's own position on its next move
    assert pos(c, other)["step"] == "lost_card" and "__resync__" in [d["node"] for d in deltas(other["call_id"])]


# ---- B2.2: the timeline names the prompt, the model and who decided


def test_an_agent_steps_rows_and_spans_carry_the_prompt_pin_and_the_reported_model(env, monkeypatch):
    from synapse.callstate import app as app_mod
    spans = []
    monkeypatch.setattr(app_mod, "emit_span", lambda name, attrs, call_id="": spans.append((name, attrs)))
    boot, _, _ = env
    c = boot()
    call = new(c)
    h = {**w(call), "X-Synapse-Model": "claude-haiku-5-5"}
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=h).status_code == 200
    assert c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=h).status_code == 200
    row = next(r for r in deltas(call["call_id"]) if r["node"] == "front__wait" and r["status"] == "done")
    held = part(c, call)["studio"]["agents"]["front_door"]  # front_door is a seed definition: pinned on the call, not in the registry
    pin = {"prompt_id": "front_door", "prompt_version": held["version"], "prompt_sha256": held["sha256"], "system_sha256": held["system_sha256"]}
    assert row["agent"] == "front_door" and row["model"] == "claude-haiku-5-5"
    assert row["prompt"] == {k: pin[k] for k in ("prompt_id", "prompt_version", "prompt_sha256", "system_sha256")}
    assert row["by"] == {"kind": "assistant"} and row["event"] == "handoff_lost_card"
    node = [a for n, a in spans if n == "flow.node" and a.get("synapse.flow.node") == "front__wait"][-1]
    assert node["synapse.prompt.version"] == pin["prompt_version"] and node["synapse.flow.model"] == "claude-haiku-5-5"
    assert not any("delta" in k or "v__" in str(v) for k, v in node.items())  # never the state delta in a span
    bad = {**w(call), "X-Synapse-Model": "x" * 200}
    c.get(url(call, "/flow"), headers=bad)  # an over-long label is dropped, never stored


def test_the_start_steps_node_runs_are_flow_node_moments_like_every_later_moves(env, monkeypatch):
    """A call that ends at its start step (a one-question chat) still counts its node runs: the creation once wrote the
    delta rows but never the flow.node spans, so Grafana's flow node panel read zero for that call."""
    from synapse.callstate import app as app_mod
    spans = []
    monkeypatch.setattr(app_mod, "emit_span", lambda name, attrs, call_id="": spans.append((name, attrs, call_id)))
    boot, _, _ = env
    c = boot()
    call = new(c)
    ran = [(r["node"], r["status"]) for r in deltas(call["call_id"]) if r["node"] != "__init__"]
    assert ran and [(a["synapse.flow.node"], a["synapse.flow.node_status"]) for n, a, cid in spans
                    if n == "flow.node" and cid == call["call_id"]] == ran


def test_an_agent_nodes_cost_is_the_model_spend_since_the_last_move_and_unknown_without_a_report(env):
    """The worker reports the call's model spend so far (X-Synapse-Cost, USD; 0 on a local model, priced free). The first
    agent row of a move takes what was spent since the previous report; a move with no report keeps cost unknown."""
    boot, _, _ = env
    c = boot()
    call = new(c)
    h = {**w(call), "X-Synapse-Cost": "0.0125"}
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=h).status_code == 200  # no move: nothing taken
    h["X-Synapse-Cost"] = "0.02"
    assert c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=h).status_code == 200
    rows = deltas(call["call_id"])
    front = next(r for r in rows if r["node"] == "front__wait" and r["event"] == "handoff_lost_card")
    assert front["cost"] == pytest.approx(0.02)  # the turn that ended at this node spent it
    assert [r["cost"] for r in rows if r.get("agent") == "lost_card"] == [0.0, 0.0]  # same move, nothing new spent
    assert next(r for r in rows if r["node"] == "front__enter").get("cost") is None  # the start: nothing reported
    h["X-Synapse-Cost"] = "0.05"
    assert c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=h).status_code == 200
    late = [r for r in deltas(call["call_id"]) if r.get("event") == "confirm_request_freeze" and r.get("agent") == "lost_card"]
    assert [r["cost"] for r in late] == [pytest.approx(0.03)]
    tl = graphexec.timeline(c.app.state.store.conn, call["call_id"])
    assert any(t.get("cost") == pytest.approx(0.03) for t in tl)
    for bad in ("-1", "nan", "1e9", "x"):  # a malformed or absurd report is dropped, never stored
        assert c.get(url(call, "/flow"), headers={**w(call), "X-Synapse-Cost": bad}).status_code == 200


def test_the_explain_timeline_folds_the_rows_into_the_state_after_each_node(env):
    boot, clk, _ = env
    c, call = handed_on(boot, clk)
    tl = graphexec.timeline(c.app.state.store.conn, call["call_id"])
    assert tl[0]["node"] == "__init__" and tl[0]["state"]["v__tries"] == 0
    states = [(t["thread"], t["node"], t["state"].get("v__tries"), t["state"].get("v__card_kind")) for t in tl]
    assert (call["call_id"], "freeze_confirm__wait", 2, "credit") in states  # tries 1 + 1 by the add reducer, not 1
    assert states[-1][0] == call["call_id"] + "/1" and states[-1][2:] == (2, "credit")  # carried into the next thread
    assert all(set(t["delta"]) <= {"step", "event", "seq"} | {k for k in t["delta"] if k.startswith("v__")} for t in tl)


# ---- deviation audit: human-in-the-loop paths the graph must not bypass


def test_an_undone_abandon_leaves_the_confirm_waiting_and_the_next_yes_goes_through_the_graph(env):
    """Audit item 4: a request refused after it abandoned a waiting confirmation puts the position back in memory while
    the checkpoint already moved in the same (committed) transaction; the next move rebuilds the head at the confirm."""
    boot, _, _ = env
    c = boot()
    call = new(c)
    to_lost_card(c, call)
    c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    r = c.post(url(call, "/action/request_order_card"), json={"card": "card-1"}, headers=w(call))
    assert r.status_code == 403 and pos(c, call)["step"] == "freeze_confirm"
    r = c.post(url(call, "/action/confirm_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    assert r.status_code == 200 and r.json()["flow"]["step"] == "freeze", r.text
    assert "__resync__" in [d["node"] for d in deltas(call["call_id"])]


def test_a_call_step_whose_target_cannot_start_takes_its_error_edge(env, monkeypatch):
    """Audit item 7: a handoff that cannot start (no active target) is the call step's `error` edge, decided inside the
    graph, here to a person (the escalate step); the call is never dropped from its flow and never ended."""
    boot, clk, _ = env
    c = boot()
    monkeypatch.setattr(c.app.state.flows, "active", lambda flow: None)
    call = new(c)
    to_lost_card(c, call)
    c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    event(c, call, "no")
    clk.t += 4000
    p = pos(c, call)
    assert (p["flow"], p["step"]) == ("graph_line", "human")
    assert [t["step"] for t in part(c, call)["trace"]][-2:] == ["handover", "human"]
    assert part(c, call)["lg"]["hops"] == []


def hop_with_studio(boot, clk, monkeypatch, target):
    c = boot()
    monkeypatch.setattr(c.app.state.studio, "call_target", target, raising=False)
    call = new(c)
    to_lost_card(c, call)
    c.post(url(call, "/action/request_freeze?flow=true"), json={"card": "card-1"}, headers=w(call))
    event(c, call, "no")
    clk.t += 4000
    pos(c, call)  # the lazy expiry takes `timeout`; its `when` route picks the call step
    return c, call


def test_a_call_step_resolves_a_studio_target_first_as_the_editors_do(env, monkeypatch):
    """flow.store.call_targets' order: the studio's active flow, then flows/. The hop pins that studio version and its agents."""
    boot, clk, _ = env
    seen = []

    def studio_target(flow):
        seen.append(flow)
        if flow != "graph_target":
            return None
        _, _, doc = c0.app.state.flows.active("graph_target")
        from synapse.flow import loader
        return ("studio", ("v900", loader.sha256(doc), doc, {"seq": 7, "version_sha": "s" * 64, "binding_version": None}))
    c0 = boot()
    c, call = hop_with_studio(boot, clk, monkeypatch, studio_target)
    p = part(c, call)
    assert "graph_target" in seen and (p["name"], p["version"]) == ("graph_target", "v900")
    assert p["studio"] == {"seq": 7, "version_sha": "s" * 64, "binding_version": None}


def test_a_damaged_studio_target_takes_the_error_edge_never_the_flows_copy(env, monkeypatch):
    boot, clk, _ = env
    c, call = hop_with_studio(boot, clk, monkeypatch, lambda flow: ("studio", None) if flow == "graph_target" else None)
    p = pos(c, call)
    assert (p["flow"], p["step"]) == ("graph_line", "human") and part(c, call)["lg"]["hops"] == []


def test_a_thread_whose_first_rows_were_trimmed_is_partial_not_folded_wrong(env):
    """The delta cap (store.DELTA_CAP) can trim a thread's __init__ row: the fold then cannot know
    the reducers, so the rows say partial and carry no state rather than a wrong one."""
    boot, _, _ = env
    c = boot()
    call = new(c)
    to_lost_card(c, call)
    store = c.app.state.store
    with c.app.state.lock, store.tx():
        store.conn.execute("DELETE FROM call_events WHERE call_id=? AND kind='call.delta' AND data LIKE ?",
                           (call["call_id"], '%"__init__"%'))
    tl = graphexec.timeline(store.conn, call["call_id"])
    assert tl and all(t.get("partial") and "state" not in t for t in tl)
