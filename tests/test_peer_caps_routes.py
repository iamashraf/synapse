"""ADR 0097 at the routes: the gateway's peer header is believed only with the shared token, live calls are capped per peer,
and new escalations per peer per hour, with fixed lines and no peer text anywhere it could be read back."""
import logging
import os

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from typing import get_args

from synapse.escalation.model import Queue, Trigger
from synapse.workers.escalation_lines import DEAD_ENDS, escalation_line
from tests.test_staff_escalation import ORIGIN, World

TOKEN = "p" * 40
PEER = "203.0.113.77"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


def token_file(tmp_path, monkeypatch, value=TOKEN):
    f = tmp_path / "peer_token"
    f.write_text(value + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("CUSTOMER_PEER_TOKEN_FILE", str(f))


def gw(peer=PEER, token=TOKEN):
    return {"X-Synapse-Peer": peer, "X-Synapse-Peer-Token": token}


@pytest.fixture
def c(tmp_path, monkeypatch):
    token_file(tmp_path, monkeypatch)
    monkeypatch.setenv("MAX_CALLS_PER_PEER", "2")
    monkeypatch.setenv("MAX_CALLS_PER_CLIENT", "12")  # as compose sets it: every gateway call shares one client address
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"))
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_a_peer_with_the_gateway_token_is_capped_on_live_calls_and_other_peers_are_not(c):
    assert [c.post("/calls", headers=gw()).status_code for _ in range(2)] == [200, 200]
    r = c.post("/calls", headers=gw())
    assert (r.status_code, r.json()["detail"]) == (429, "too many live calls") and int(r.headers["Retry-After"]) >= 1
    assert c.post("/calls", headers=gw(peer="198.51.100.9")).status_code == 200
    assert c.post("/calls").status_code == 200  # no header: today's per-client key alone


@pytest.mark.parametrize("token", ["", "q" * 40, TOKEN[:-1], TOKEN + "x"])
def test_the_peer_header_without_the_exact_token_is_ignored(c, token):
    assert [c.post("/calls", headers=gw(token=token)).status_code for _ in range(3)] == [200] * 3
    assert c.app.state.limiter._peer_of == {}


def test_the_peer_header_is_ignored_when_no_token_is_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("CUSTOMER_PEER_TOKEN_FILE", raising=False)
    monkeypatch.setenv("MAX_CALLS_PER_PEER", "1")
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"))
    cl = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert [cl.post("/calls", headers=gw(token="")).status_code for _ in range(2)] == [200, 200]


def test_a_short_token_file_is_refused_and_the_header_ignored(tmp_path, monkeypatch, caplog):
    token_file(tmp_path, monkeypatch, value="short")
    monkeypatch.setenv("MAX_CALLS_PER_PEER", "1")
    with caplog.at_level(logging.WARNING):
        app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"))
    assert "shorter than 32" in caplog.text and "short\n" not in caplog.text
    cl = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert [cl.post("/calls", headers=gw(token="short")).status_code for _ in range(2)] == [200, 200]


def test_an_overlong_peer_header_is_ignored(c):
    assert [c.post("/calls", headers=gw(peer="x" * 65)).status_code for _ in range(3)] == [200] * 3


def test_neither_the_peer_nor_its_key_reaches_the_audit_log_the_store_or_the_logs(c, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        cid = c.post("/calls", headers=gw()).json()["call_id"]
        for _ in range(2):
            c.post("/calls", headers=gw())  # the third is a peer_cap refusal and its audit row
    key = c.app.state.limiter._peer_of[cid]
    assert len(key) == 64 and PEER not in key
    rows = (tmp_path / "audit.jsonl").read_text()
    assert '"peer_cap"' in rows
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p.name != "peer_token")
    for text in (PEER, key, TOKEN):
        assert text not in rows and text not in caplog.text and text.encode() not in stored
    assert c.app.state.calls[cid]["client"] == "testclient"  # the record keeps the connection address, as before


# --- escalations


def peer_call(w, peer=PEER):
    r = w.c.post("/calls", headers=gw(peer))
    assert r.status_code == 200, r.text
    cid = r.json()["call_id"]
    return cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


def esc(w, cid, h, trigger="caller_request", reason="asked_for_person"):
    return w.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": trigger, "reason": reason})


@pytest.fixture
def w(tmp_path, monkeypatch):
    token_file(tmp_path, monkeypatch)
    monkeypatch.setenv("ESCALATIONS_PER_PEER_HOUR", "2")
    monkeypatch.setenv("MAX_CALLS_PER_PEER", "12")
    monkeypatch.setenv("MAX_CALLS_PER_CLIENT", "12")
    world = World(tmp_path, monkeypatch)
    world.ready()
    return world


def cancel(w, cid, h):
    assert w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={}).status_code == 200


def test_new_escalations_are_capped_per_peer_with_the_fixed_line_and_no_row(w):
    a, ha = peer_call(w)
    b, hb = peer_call(w)
    assert esc(w, a, ha).json()["mode"] == "waiting"
    cancel(w, a, ha)
    assert esc(w, b, hb).json()["mode"] == "waiting"  # a second call from the same peer counts toward the same cap
    cancel(w, b, hb)
    r = esc(w, a, ha)
    body = r.json()
    assert r.status_code == 200 and body["mode"] == "active" and body["eid"] is None and body["state"] == "refused"
    assert body["directives"][-1]["key"] == "escalation_limit"
    assert escalation_line("escalation_limit") == ("I can't ask the team again just now, so I'll keep helping you myself. "
                                                   "You can also start a chat or call back later.")
    assert "escalation_limit" in DEAD_ENDS  # a step whose only way on is a person ends politely, as for nobody free
    assert w.app.state.escalation.store.open_escalation_of(a) is None
    rows = [x for x in w.rows() if x["action"] == "escalation.raise" and x["call_id"] == a]
    assert rows[-1]["outcome"] == "ok" and rows[-1]["reason"] == "escalation limit" and rows[-1]["resource"] is None
    c, hc = peer_call(w, peer="198.51.100.9")
    assert esc(w, c, hc).json()["mode"] == "waiting"  # another peer is counted apart


def test_a_retrigger_on_an_open_row_is_not_counted(w):
    a, ha = peer_call(w)
    for _ in range(4):  # R18: the open row moves, no new row
        assert esc(w, a, ha).json()["mode"] == "waiting"
    cancel(w, a, ha)
    assert esc(w, a, ha).json()["mode"] == "waiting"  # only the first one counted


def test_the_hour_slides(w):
    a, ha = peer_call(w)
    for _ in range(2):
        esc(w, a, ha)
        cancel(w, a, ha)
    assert esc(w, a, ha).json()["eid"] is None
    lim = w.app.state.limiter  # an hour passes: every counted time moves an hour back
    lim._escalations = {k: [t - 3600 for t in v] for k, v in lim._escalations.items()}
    assert esc(w, a, ha).json()["mode"] == "waiting"


@pytest.mark.parametrize("trigger", get_args(Trigger))  # the source's own list: a trigger added later is covered too
def test_no_trigger_bypasses_the_cap_and_every_one_counts(w, trigger):
    """Nothing is exempt (ADR 0097): the worker's /escalate takes any Trigger, so every name is one a caller can cause."""
    a, ha = peer_call(w)
    assert esc(w, a, ha, trigger).json()["mode"] == "waiting"  # it counts: one of the peer's two
    cancel(w, a, ha)
    assert esc(w, a, ha).json()["mode"] == "waiting"
    cancel(w, a, ha)
    r = esc(w, a, ha, trigger).json()
    assert (r["eid"], r["state"], r["mode"], r["directives"][-1]["key"]) == (None, "refused", "active", "escalation_limit")


def test_every_engine_trigger_call_site_passes_the_cap():
    """A new call site that forgets admit= would open rows with no bound: every one in the source must pass it."""
    import ast
    import pathlib
    sites = []
    for f in pathlib.Path("synapse").rglob("*.py"):
        if "node_modules" in f.parts:
            continue
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "trigger" \
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "eng":
                sites.append((f.name, n.lineno, any(k.arg == "admit" for k in n.keywords)))
    assert len(sites) >= 3 and all(ok for *_, ok in sites), sites  # guard_flag, escalate_after, /escalate


def test_a_transfer_is_not_counted(w):
    a, ha = peer_call(w)
    eng = w.app.state.escalation
    eid = esc(w, a, ha).json()["eid"]
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    eng.track_seen(a)  # live
    with eng.store.tx():
        eng.store.put_queues([*eng.store.queues(), Queue("spec", "Specialists", (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0)],
                             eng.store.queue_map())
    w.ready("bob")
    w.t += 1
    eng.transfer("ann", eid, "spec")
    assert eng.store.open_escalation_of(a).trigger == "transfer"
    assert [len(v) for v in w.app.state.limiter._escalations.values()] == [1]


def test_a_call_without_a_peer_has_its_own_count(w):
    cids = []
    for _ in range(2):
        cid = w.c.post("/calls").json()["call_id"]  # no gateway header: the client address is shared, so never one bucket
        cids.append((cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}))
    for cid, h in cids:
        for _ in range(2):
            assert esc(w, cid, h).json()["mode"] == "waiting"
            cancel(w, cid, h)
    assert all(esc(w, cid, h).json()["eid"] is None for cid, h in cids)


def test_a_repeated_hop_limit_escalation_from_call_state_is_capped_and_says_the_line(w):
    """The call-state trigger: each refused handoff past the limit fires hop_limit again once the last row has closed."""
    from tests.test_callstate import handoff, worker
    call = w.c.post("/calls", headers=gw()).json()
    a = call["call_id"]
    call["worker_token"] = w.app.state.calls[a]["worker_token"]
    w.c.post(f"/calls/{a}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    w.app.state.calls[a]["record"].hops = 6
    eng = w.app.state.escalation
    for _ in range(2):
        assert handoff(w.c, call, "lost_card").status_code == 403
        assert eng.store.open_escalation_of(a).trigger == "hop_limit"
        eng.cancel(a)
    assert handoff(w.c, call, "lost_card").status_code == 403  # the answer never changes
    assert eng.store.open_escalation_of(a) is None
    assert eng.directive_json(a, 0)[-1]["key"] == "escalation_limit"  # the worker's directive poll says it
    capped = [x for x in w.rows() if x["action"] == "escalation.raise" and x["call_id"] == a]
    assert capped == [{**capped[0], "customer_id": None, "outcome": "ok", "reason": "escalation limit", "resource": None}]


def test_a_capped_escalate_closes_its_chain_attempt_as_ok_and_both_rows_name_the_cap(tmp_path, monkeypatch):
    """The request answered 200, so the chain's outcome is ok; its reason says no row was opened."""
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    token_file(tmp_path, monkeypatch)
    monkeypatch.setenv("ESCALATIONS_PER_PEER_HOUR", "1")
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    w.ready()
    a, ha = peer_call(w)
    esc(w, a, ha)
    cancel(w, a, ha)
    assert esc(w, a, ha).json()["eid"] is None
    rows = chain_rows(chain, action="escalation.raise", call_id=a)
    assert [(r["kind"], r["decision"], r["reason"]) for r in rows][-2:] == [("attempt", "allow", "allowed"), ("outcome", "ok", "escalation limit")]
    assert [x["reason"] for x in w.rows() if x["action"] == "escalation.raise" and x["call_id"] == a][-1] == "escalation limit"
    assert PEER not in str(rows)


# --- the global ceiling and the flooders (ADR 0097: nothing is exempt)


@pytest.fixture
def g(tmp_path, monkeypatch):
    """A tight ceiling: three new escalations an hour across everyone; each peer may have ten."""
    token_file(tmp_path, monkeypatch)
    monkeypatch.setenv("ESCALATIONS_PER_PEER_HOUR", "10")
    monkeypatch.setenv("ESCALATIONS_GLOBAL_HOUR", "3")
    monkeypatch.setenv("MAX_CALLS_PER_PEER", "12")
    monkeypatch.setenv("MAX_CALLS_PER_CLIENT", "12")
    monkeypatch.setenv("MAX_CONCURRENT_CALLS", "40")
    monkeypatch.setenv("CALL_RATE_LIMIT", "1000")
    world = World(tmp_path, monkeypatch)
    world.ready()
    return world


def plain_call(w):
    cid = w.c.post("/calls").json()["call_id"]  # no gateway header: no peer key
    return cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


def test_a_flooder_with_a_peer_key_is_stopped_by_its_own_bound_and_leaves_the_ceiling_for_others(tmp_path, monkeypatch):
    token_file(tmp_path, monkeypatch)
    monkeypatch.setenv("ESCALATIONS_PER_PEER_HOUR", "2")
    monkeypatch.setenv("ESCALATIONS_GLOBAL_HOUR", "3")
    monkeypatch.setenv("MAX_CALLS_PER_PEER", "12")
    monkeypatch.setenv("MAX_CALLS_PER_CLIENT", "12")
    w = World(tmp_path, monkeypatch)
    w.ready()
    a, ha = peer_call(w)
    got = []
    for _ in range(20):
        got.append(esc(w, a, ha).json()["eid"] is not None)
        cancel(w, a, ha) if w.app.state.escalation.store.open_escalation_of(a) else None
    assert got == [True, True] + [False] * 18
    b, hb = peer_call(w, peer="198.51.100.9")
    assert esc(w, b, hb).json()["mode"] == "waiting"  # 18 refusals took nothing from the ceiling: the third of three is still free


def test_a_flooder_without_a_peer_key_is_stopped_by_the_ceiling(g):
    got = []
    for _ in range(8):
        cid, h = plain_call(g)  # every call counts on its own id, so only the ceiling can stop many calls
        got.append(esc(g, cid, h).json()["eid"] is not None)
        cancel(g, cid, h) if g.app.state.escalation.store.open_escalation_of(cid) else None
    assert got == [True] * 3 + [False] * 5
    cid, h = peer_call(g)
    assert esc(g, cid, h).json()["eid"] is None  # the cost: everyone else is refused too until the hour moves on


def three_misses(w, cid_typed):
    """A new call, three keypad misses on `cid_typed`: the third fires account_locked. -> the third answer and the call."""
    from tests.test_callstate import verify, worker
    call = w.c.post("/calls").json()
    call["worker_token"] = w.app.state.calls[call["call_id"]]["worker_token"]
    w.c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    rs = [verify(w.c, call, pin="0000", cid=cid_typed) for _ in range(3)]
    return rs[-1], call["call_id"]


def test_a_flooder_cycling_three_wrong_pins_per_call_hits_the_ceiling_with_one_answer_for_any_account(g, tmp_path, monkeypatch):
    """account_locked counts: each call's third miss is one new escalation. Past the ceiling a known, an unknown and a
    locked id get the same 401, the same line and the same audit reason (no oracle)."""
    eng = g.app.state.escalation
    for typed in ("C9001", "C9002", "C9003"):  # unknown ids: three escalations use up the ceiling
        r, cid = three_misses(g, typed)
        assert eng.store.open_escalation_of(cid).trigger == "account_locked"
        eng.cancel(cid)
    seen = []
    for typed in ("C1001", "C9004", "C1001"):  # known, unknown, then known and now locked
        r, cid = three_misses(g, typed)
        rows = [x for x in g.rows() if x["action"] == "escalation.raise" and x["call_id"] == cid]
        seen.append((r.status_code, r.json()["detail"], eng.store.open_escalation_of(cid), eng.directive_json(cid, 0)[-1]["key"],
                     [(x["outcome"], x["reason"], x["customer_id"], x["resource"]) for x in rows]))
    assert seen[0] == (401, "verification failed", None, "escalation_limit", [("ok", "escalation limit", None, None)])
    assert seen[0] == seen[1] == seen[2]


def test_the_guard_flag_escalation_counts_and_is_capped_with_the_line(g):
    for _ in range(3):  # use up the ceiling
        cid, h = plain_call(g)
        esc(g, cid, h)
        cancel(g, cid, h)
    cid, h = plain_call(g)
    h["X-Caller-Sid"] = "PA_first"
    assert g.c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert g.c.post(f"/calls/{cid}/guard_flag", headers=h, json={"kind": "injection"}).status_code == 204
    eng = g.app.state.escalation
    assert eng.store.open_escalation_of(cid) is None and eng.directive_json(cid, 0)[-1]["key"] == "escalation_limit"
    rows = [x for x in g.rows() if x["action"] == "escalation.raise" and x["call_id"] == cid]
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rows] == [("ok", "escalation limit", None)]
    assert g.app.state.calls[cid]["guard_locked"] is True
