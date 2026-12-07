"""Call-state's graph engine on Postgres (FLOW_EXEC=graph): LangGraph's stock sync saver, bound for one move to W, the
store's one connection, inside the transaction `mutate` already holds. The call row, the bank rows, the `call.delta`
rows and every checkpoint commit or roll back together (lock-design rule 4; e7 P2).

langgraph is imported inside functions only: call-state imports this module whatever FLOW_EXEC says."""
import contextlib
import contextvars
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from synapse.callstate import pgconn

log = logging.getLogger("synapse.callstate")


def setup(admin) -> None:
    """The saver's tables and migrations, on the startup's own autocommit connection under K_MIGRATE: its CREATE INDEX
    CONCURRENTLY cannot run in a transaction, and two starters must not apply a migration twice. Never in a request."""
    from langgraph.checkpoint.postgres import PostgresSaver
    PostgresSaver(admin).setup()


def prune(admin, threads) -> None:
    """Keeps each thread's latest checkpoint (still resumable) and deletes the rest. On its own connection: the saver's
    prune opens one transaction per thread with its own isolation level, which cannot nest inside W's transaction."""
    from langgraph.checkpoint.postgres import PostgresSaver
    PostgresSaver(admin).prune(list(threads), strategy="keep_latest")


class PgBinder:
    """Binds the stock saver to W's live connection for one move. Only the thread that owns the open transaction may
    bind (PgConn.raw), and the connection is never kept: a reconnect between moves replaces it."""

    def __init__(self, conn):
        self._conn = conn

    def bind(self, graph):
        from langgraph.checkpoint.postgres import PostgresSaver
        return graph.copy(update={"checkpointer": PostgresSaver(self._conn.raw())})

    @contextlib.contextmanager
    def deadline(self):
        """The client deadline over a whole run: the saver's statements bypass PgConn, so a frozen server must still cut
        the socket and free the app lock (B1's black-holed-server fix)."""
        with pgconn.watchdog.guard(self._conn.raw(), pgconn.DEADLINE_S):
            yield


# ---- the moves of one call

DURABILITY = "exit"  # the transaction is the durability unit: one checkpoint per move, written before COMMIT (B2.0 measured)
TABLES = ("checkpoints", "checkpoint_writes", "checkpoint_blobs")


class GraphFault(Exception):
    """The graph could not make a move (a build fault, a refused write, a broken thread, any error inside the run). The
    caller rolls the whole transaction back and hands the call to a person; `reason` is a fixed code."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(f"{reason}: {message}" if message else reason)
        self.reason = reason


@dataclass
class Host:
    """What a graph move needs from the transaction that runs it: set by `mutate` and by the start of a call, for the
    length of that transaction only. `rows` are the `call.delta` event rows, written in the same transaction; `spans`
    are emitted after the commit."""
    call_id: str
    binder: PgBinder
    cache: Any  # graphhost.GraphCache(hosted=True)
    resolve: Callable[[str], tuple[str, str, Any] | None]  # flow id -> (version, sha256, doc) of its active version
    rows: list = field(default_factory=list)
    spans: list = field(default_factory=list)


HOST: contextvars.ContextVar[Host | None] = contextvars.ContextVar("graph_host", default=None)


@contextlib.contextmanager
def hosting(host: Host):
    token = HOST.set(host)
    try:
        yield host
    finally:
        HOST.reset(token)


def _host() -> Host:
    host = HOST.get()
    if host is None:  # a graph move must run inside a call's transaction, never beside it
        raise GraphFault("no_transaction", "a graph move ran outside a call's transaction")
    return host


def _vars(doc, values: dict) -> dict:
    from synapse.workers.flow_graph import channel
    return {k: values[channel(k)] for k in doc.state if channel(k) in values}


def _wanted(doc, part: dict, pos) -> dict:
    from synapse.workers.flow_graph import channel
    return {"step": pos.step, "seq": pos.transitions + 1, **{channel(k): v for k, v in (part.get("vars") or {}).items()}}


def _row(host: Host, part: dict, node: str, delta: dict, **more) -> None:
    host.rows.append({"thread": part["lg"]["thread"], "flow": part["name"], "version": part["version"], "node": node,
                      "step": more.pop("step", None), "delta": delta, "status": more.pop("status", "done"), **more})


def _record_rows(host: Host, part: dict, move) -> None:
    for r in move.records:
        _row(host, part, r.node, r.delta, step=r.step, status=r.status, ns=r.ns, lg_step=r.lg_step, started=r.started,
             ended=r.ended, duration_ms=r.duration_ms, agent=r.agent, tool=r.tool, cost=r.cost)
        host.spans.append(r.span_attributes())


def _can_hop(host: Host, part: dict, step) -> bool:
    """A call step's effect: the handoff can start (the target has an active version that builds, every carried key is
    declared there with the same type, and the call is under the depth cap), else its `error` edge is taken."""
    from synapse.flow.validate import MAX_CALL_DEPTH
    if len(part["lg"]["hops"]) >= MAX_CALL_DEPTH:
        return False
    found = host.resolve(step.flow)
    if found is None:
        return False
    _, sha, target = found
    here = flowstate_doc(part)
    if any(k not in target.state or target.state[k].type != here.state[k].type for k in step.carry):
        return False
    try:
        host.cache.get(target, sha)
    except Exception:  # a target that cannot be built is a handoff that cannot start
        return False
    return True


def flowstate_doc(part: dict):
    from synapse.callstate import flowstate
    return flowstate.doc_of(part)


def _ctx(host: Host, part: dict, doc):
    from synapse.callstate import graphhost as gh
    from synapse.workers.flow_graph import HANDOFF

    def effect(step_id: str, state: dict) -> str | None:  # may run on a LangGraph pool thread: no store access here
        step = doc.steps[step_id]
        if step.type == "call":
            return HANDOFF if _can_hop(host, part, step) else "error"
        return None
    return gh.RunCtx(host.call_id, effect, doc)


def _run(host: Host, fn):
    """A graph run: any fault other than the database's becomes a GraphFault, which rolls the transaction back."""
    import psycopg
    from synapse.callstate import graphhost as gh
    try:
        with host.binder.deadline():
            return fn()
    except (psycopg.Error, GraphFault):
        raise
    except gh.HostRefused as e:
        raise GraphFault(e.reason, e.message) from e
    except Exception as e:
        log.error("call %s: graph run failed: %s", host.call_id, type(e).__name__)
        raise GraphFault("graph_error", type(e).__name__) from e


def _apply(host: Host, part: dict, move, event: str, now: float, wall: float, audit, *, fresh: bool = False) -> None:
    """Writes what the move did onto the part: the trace of each step it entered, the position it stopped at, the author
    values. A call step that handed off starts the next flow's thread (new thread per hop). `fresh`: the move started a
    thread, whose start step flowstate.new (or the hop) already placed."""
    from synapse.callstate import flowstate
    from synapse.flow import machine
    from synapse.workers.flow_graph import HANDOFF
    _record_rows(host, part, move)
    doc, before, led = flowstate.doc_of(part), flowstate.position(part), event
    for r in move.records:
        if r.ns or not r.node.endswith("__enter") or r.step is None:
            continue
        if fresh:  # the start step: already the position, entered by this move
            fresh, led = False, r.delta.get("event")
            continue
        pos = machine.Position(r.step, now, now + getattr(doc.steps[r.step], "timeout_s", machine.NO_DEADLINE_S), 0,
                               before.transitions + 1, False)
        flowstate._record(part, pos, led, before.step, before.transitions, wall)
        audit("enter", r.step)
        before, led = pos, r.delta.get("event")
    if before.transitions + 1 != move.values["seq"] or before.step != move.values["step"]:
        raise GraphFault("graph_disagrees", f"position {before.step}/{before.transitions} against the graph's head")
    part["vars"] = _vars(doc, move.values)
    step = doc.steps[before.step]
    if not move.waiting and step.type == "call" and led == HANDOFF:
        _hop(host, part, step, move.values, now, wall, audit)


def _hop(host: Host, part: dict, step, values: dict, now: float, wall: float, audit) -> None:
    import json
    from synapse.callstate import flowstate, graphhost as gh
    from synapse.flow import loader, machine
    from synapse.workers.flow_graph import HANDOFF, channel, initial_state
    version, sha, target = host.resolve(step.flow)  # _can_hop found it in this same move
    lg = part["lg"]
    hop = {"flow": part["name"], "version": part["version"], "step": part["pos"]["step"], "thread": lg["thread"]}
    part.update(name=step.flow, version=version, sha256=sha, doc=json.loads(loader.canonical(target)))
    part["lg"] = {"thread": f"{host.call_id}/{len(lg['hops']) + 1}", "hops": [*lg["hops"], hop]}
    part["vars"] = {k: v.default for k, v in target.state.items()} | {k: values[channel(k)] for k in step.carry}
    part.pop("resume", None)  # an escalation's saved position belonged to the flow that handed off
    initial = initial_state(target) | {channel(k): values[channel(k)] for k in step.carry} | {"seq": values["seq"]}
    seq = values["seq"]  # the hop is a transition: the fence's count goes on, never back
    pos = machine.Position(target.start, now, now + getattr(target.steps[target.start], "timeout_s", machine.NO_DEADLINE_S),
                           0, seq, False)
    flowstate._record(part, pos, HANDOFF, hop["step"], seq - 1, wall)
    audit("enter", target.start)
    _row(host, part, "__init__", initial, step=target.start)
    g = _run(host, lambda: host.cache.get(target, sha))
    move = _run(host, lambda: gh.start(g, host.binder, part["lg"]["thread"], initial, _ctx(host, part, target),
                                       durability=DURABILITY))
    _apply(host, part, move, HANDOFF, now, wall, audit, fresh=True)


def start(part: dict, now: float, wall: float, audit) -> None:
    """A call just pinned to the graph engine: its first thread (named after the call) runs to the start step's wait."""
    from synapse.callstate import flowstate, graphhost as gh
    from synapse.workers.flow_graph import initial_state
    host = _host()
    doc = flowstate.doc_of(part)
    part.update(exec="graph", lg={"thread": host.call_id, "hops": []}, vars={k: v.default for k, v in doc.state.items()})
    initial = initial_state(doc)
    _row(host, part, "__init__", initial, step=doc.start)
    g = _run(host, lambda: host.cache.get(doc, part["sha256"]))
    move = _run(host, lambda: gh.start(g, host.binder, host.call_id, initial, _ctx(host, part, doc), durability=DURABILITY))
    _apply(host, part, move, "start", now, wall, audit, fresh=True)


def enter(part: dict, event: str, now: float, wall: float, audit) -> None:
    """flowstate.enter's graph path. The machine refuses first (no edge, not due, the cap), before the graph or the part
    changes; then the graph's router picks the step (a `when` route included) and its nodes write `set`."""
    from synapse.callstate import flowstate, graphhost as gh
    from synapse.flow import machine
    from synapse.flow.machine import Refused
    host = _host()
    doc, pos = flowstate.doc_of(part), flowstate.position(part)
    try:
        machine.apply(doc, pos, event, now)
    except Refused as e:
        audit("refused", e.reason)
        raise
    g = _run(host, lambda: host.cache.get(doc, part["sha256"]))
    thread = part["lg"]["thread"]

    def move():
        bound = host.binder.bind(g)
        st = bound.get_state({"configurable": {"thread_id": thread}})
        want = _wanted(doc, part, pos)
        if (st.created_at is None or any(t.error is not None for t in st.tasks) or tuple(st.next) != (f"{pos.step}__wait",)
                or any(st.values.get(k) != v for k, v in want.items())):
            # the position moved without the graph (an escalation's resume, unconfirm after a restart, an undone
            # move) or the thread is gone: call-state's position is the truth, the head is rebuilt there
            gh.resync(g, host.binder, thread, {"event": None, **want}, as_node=f"{pos.step}__enter")
            _row(host, part, "__resync__", want, step=pos.step)
        return gh.dispatch(g, host.binder, thread, event, _ctx(host, part, doc), durability=DURABILITY)
    _apply(host, part, _run(host, move), event, now, wall, audit)


def delete_threads(conn, call_id: str) -> None:
    """Erasure: every checkpoint of the call, its first thread and every hop's (`<call>/<n>`), in the caller's open
    transaction. No-op where the graph engine never set up its tables."""
    if "checkpoints" not in pgconn.tables(conn):
        return
    for table in TABLES:
        conn.execute(f"DELETE FROM {table} WHERE thread_id = ? OR thread_id LIKE ?", (call_id, call_id + "/%"))
