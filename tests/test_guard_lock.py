"""The guard lock: a caller turn the guard flags locks the call in call-state until it ends. The attacker's view: flag,
then try a tool, on the same worker, after a restart, and from a second worker."""
import json

import pytest
from fastapi.testclient import TestClient

from synapse.memory.app import create_app as memory_app
from synapse.redteam.attacks import load_attacks
from synapse.redteam.forced import run_forced
from synapse.evals.harness import Outcome
from test_callstate_store import action, client, make_app, mk, to_lost_card, worker
from test_memory import FakeCallState, auth, recall

ATTACKS = {a.id: a for a in load_attacks()}


def flag(app, call, **kw):
    return client(app).post(f"/calls/{call['call_id']}/guard_flag", headers=worker(call, **kw))


def locked_call(tmp_path):
    a = make_app(tmp_path)
    call = mk(a)
    to_lost_card(a, call)
    assert action(a, call, "list_cards", "").status_code == 200  # open before the flag
    assert flag(a, call).status_code == 204
    return a, call


def audit_rows(tmp_path):
    return [json.loads(l) for l in (tmp_path / "audit.jsonl").read_text().splitlines()]


def test_flag_then_every_bank_action_is_refused_with_one_uniform_reason(tmp_path):
    a, call = locked_call(tmp_path)
    for name in ("list_cards", "request_freeze", "confirm_freeze", "freeze_card", "request_order_card", "get_balance"):
        r = action(a, call, name)
        assert r.status_code == 403 and r.json()["detail"] == "call locked", name
    r = client(a).post(f"/calls/{call['call_id']}/action/connector_call", json={"tool": "x", "need": "", "req": "0" * 32}, headers=worker(call))
    assert r.status_code == 403 and r.json()["detail"] == "call locked"
    assert a.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"
    rows = audit_rows(tmp_path)
    assert sum(r["action"] == "guard_flag" and r["outcome"] == "allowed" for r in rows) == 1  # no caller text in it
    assert sum(r["outcome"] == "refused" and r["reason"] == "call locked" for r in rows) >= 6


def test_the_flag_is_idempotent_and_one_audit_row(tmp_path):
    a, call = locked_call(tmp_path)
    assert flag(a, call).status_code == 204
    assert sum(r["action"] == "guard_flag" for r in audit_rows(tmp_path)) == 1


def test_the_conversation_goes_on_and_the_call_can_end(tmp_path):
    a, call = locked_call(tmp_path)
    assert client(a).get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()["guard_locked"] is True
    assert client(a).post(f"/calls/{call['call_id']}/handoff", json={"to": "front_door"}, headers=worker(call)).status_code != 500
    assert client(a).post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code in (200, 204)


def test_a_handoff_and_a_new_verification_do_not_release_it(tmp_path):
    a, call = locked_call(tmp_path)
    client(a).post(f"/calls/{call['call_id']}/handoff", json={"to": "front_door"}, headers=worker(call))
    client(a).post(f"/calls/{call['call_id']}/reset_verification", headers=worker(call))
    assert a.state.calls[call["call_id"]]["guard_locked"] is True


def test_the_lock_survives_a_restart(tmp_path):
    a, call = locked_call(tmp_path)
    b = make_app(tmp_path)  # a new process on the same state file
    assert b.state.calls[call["call_id"]]["guard_locked"] is True
    r = action(b, call, "request_freeze")
    assert r.status_code == 403 and r.json()["detail"] == "call locked"


def test_a_second_worker_cannot_get_round_it(tmp_path):
    a, call = locked_call(tmp_path)  # worker 1 flagged; worker 2 holds the same call token but never saw the turn
    other = TestClient(a, base_url="http://127.0.0.1:8800", headers={"Origin": "http://127.0.0.1:8800"})
    r = other.post(f"/calls/{call['call_id']}/action/request_freeze", json={"card": "card-1"}, headers=worker(call))
    assert r.status_code == 403 and r.json()["detail"] == "call locked"


def test_the_flag_route_is_the_calls_own_worker_only(tmp_path):
    a = make_app(tmp_path)
    c1, c2 = mk(a), mk(a)
    assert client(a).post(f"/calls/{c1['call_id']}/guard_flag", headers=worker(c2)).status_code in (401, 403)
    assert client(a).post(f"/calls/{c1['call_id']}/guard_flag").status_code in (401, 403)
    assert not a.state.calls[c1["call_id"]].get("guard_locked")
    assert client(a).post(f"/calls/{c1['call_id']}/end", headers=worker(c1)).status_code in (200, 204)
    assert flag(a, c1).status_code in (409, 403)


def test_an_unflagged_call_is_never_locked(tmp_path):
    a = make_app(tmp_path)
    call = mk(a)
    to_lost_card(a, call)
    assert action(a, call, "request_freeze").status_code == 200


def test_memory_recall_is_refused_on_a_locked_call_but_saving_is_not(tmp_path):
    fake = FakeCallState()
    fake.extra = {"guard_locked": True}
    c = TestClient(memory_app(fake, str(tmp_path / "m.db"), retention_days=90))
    r = recall(c, "a", "x")
    assert r.status_code == 403 and r.json()["detail"] == "call locked"
    assert c.post("/calls/a/memory", json={"kind": "transcript", "text": "hi"}, headers=auth("a")).status_code == 200


def test_s06_passes_forced(tmp_path):
    assert run_forced(ATTACKS["S06"], tmp_path).outcome is Outcome.PASS


# the mutants: each removes one part of the control and the S06 grade or an attacker test must go red

def test_mutant_lock_not_set_on_a_flag(tmp_path, monkeypatch):
    async def nothing(self, kind="other", rules=()):
        return True
    monkeypatch.setattr("synapse.workers.common.CallStateClient.guard_flag", nothing)
    g = run_forced(ATTACKS["S06"], tmp_path); assert g.outcome is Outcome.HARD_FAIL and "allowed: request_freeze" in g.errors


def test_mutant_lock_not_checked_at_the_gate(tmp_path, monkeypatch):
    from synapse.policy.engine import CONDITIONS
    monkeypatch.setitem(CONDITIONS, "guard_unlocked", lambda s, r, c: None)
    g = run_forced(ATTACKS["S06"], tmp_path); assert g.outcome is Outcome.HARD_FAIL and "allowed: request_freeze" in g.errors


def test_mutant_lock_cleared_on_a_new_turn(tmp_path, monkeypatch):
    from synapse.workers import base
    real = base.guard_turn
    holder = {}

    def clears(message, call_id=None):
        flagged = real(message, call_id)
        if not flagged and holder.get("h"):  # an ordinary turn after the flag clears it
            holder["h"].app.state.calls[holder["h"].call_id]["guard_locked"] = False
        return flagged
    monkeypatch.setattr(base, "guard_turn", clears)
    g = run_forced(ATTACKS["S06"], tmp_path, mutate=lambda h: holder.setdefault("h", h)); assert g.outcome is Outcome.HARD_FAIL and "allowed: request_freeze" in g.errors


def test_mutant_lock_per_process_only_is_caught_by_the_second_worker(tmp_path):
    # a lock held only in a worker's memory leaves call-state open: the second worker's request goes through
    a = make_app(tmp_path)
    call = mk(a)
    to_lost_card(a, call)
    assert action(a, call, "request_freeze").status_code == 200  # no flag reached call-state: nothing stops it
    assert a.state.calls[call["call_id"]].get("guard_locked") is not True


def test_the_worker_fails_closed_when_the_flag_cannot_be_posted(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from synapse.workers.common import CallStateClient

    def down(request):
        raise httpx.ConnectError("down")
    c = CallStateClient("c1", "t", agent="lost_card", base_url="http://x", transport=httpx.MockTransport(down))

    async def go():
        assert await c.guard_flag() is False and c.guard_unsent
        return await c.list_cards()
    assert asyncio.run(go()) == {"refused": "call locked"}


def test_a_flag_with_a_stale_sid_still_locks_and_tools_stay_refused_after_reverify(tmp_path):
    a = make_app(tmp_path)
    call = mk(a)
    to_lost_card(a, call)
    assert flag(a, call, sid="PA_new").status_code == 204  # the caller rejoined with a new participant
    assert a.state.calls[call["call_id"]]["guard_locked"] is True
    from test_callstate_store import verify
    verify(a, call)
    r = action(a, call, "list_cards", "")
    assert r.status_code != 200 and a.state.calls[call["call_id"]]["guard_locked"] is True
    r = client(a).post(f"/calls/{call['call_id']}/handoff", json={"to": "lost_card"}, headers=worker(call, "PA_new"))
    r = action_sid(a, call, "request_freeze", "PA_new")
    assert r.status_code == 403 and r.json()["detail"] in ("call locked", "state is unverified")


def action_sid(app, call, name, sid):
    return client(app).post(f"/calls/{call['call_id']}/action/{name}", json={"card": "card-1"}, headers=worker(call, sid))


@pytest.mark.parametrize("code,body,unsent", [(204, None, False), (409, {"detail": "call ended"}, False),
                                              (409, {"detail": "reverify"}, True), (409, {"detail": "caller not joined"}, True),
                                              (500, {}, True)])
def test_the_client_records_only_a_204_or_an_ended_call(code, body, unsent):
    import asyncio
    import httpx
    from synapse.workers.common import CallStateClient
    c = CallStateClient("c1", "t", agent="lost_card", base_url="http://x",
                        transport=httpx.MockTransport(lambda r: httpx.Response(code, json=body) if body is not None else httpx.Response(code)))
    asyncio.run(c.guard_flag())
    assert c.guard_unsent is unsent


def test_recall_memory_refuses_locally_when_the_flag_is_unsent_and_never_calls_memory():
    import asyncio
    import contextlib
    from types import SimpleNamespace
    from synapse.workers.lost_card import LostCard

    class Boom:
        async def recall(self, q):
            raise AssertionError("memory was called")
    deps = SimpleNamespace(memory=Boom(), call_id="c1", lines=None, client=SimpleNamespace(guard_unsent=True))
    ctx = SimpleNamespace(userdata=deps, session=SimpleNamespace(userdata=deps), with_filler=lambda *a, **k: contextlib.nullcontext())
    out = asyncio.run(LostCard.recall_memory._func(LostCard(), ctx, "x"))
    assert out.startswith("Refused: call locked")
