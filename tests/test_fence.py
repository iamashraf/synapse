"""A worker whose token was replaced leaves: a 403 "bad token" from call-state or memory shuts the job down. A policy
refusal is also a 403 but has another detail and changes nothing. The exit is logged with the client class, not audited:
the worker has no audit writer, and the watcher's redispatch rows already record the churn."""
import asyncio
import logging

import httpx
import pytest
from session_harness import fake_job_ctx, lost_card_harness

from synapse.workers import agent
from synapse.workers.common import CallStateClient, MemoryClient


def clients(status, detail):
    handler = lambda request: httpx.Response(status, json={"detail": detail})  # noqa: E731
    transport = httpx.MockTransport(handler)
    return [CallStateClient("c1", "t", agent="front_door", base_url="http://x", transport=transport),
            MemoryClient("c1", "t", agent="front_door", base_url="http://x", transport=transport)]


async def poke(c):
    try:
        await (c.get_state() if isinstance(c, CallStateClient) else c.recall("q"))
    except httpx.HTTPStatusError:
        pass


@pytest.mark.parametrize("which", [0, 1])
def test_bad_token_calls_on_fenced(which):
    c = clients(403, "bad token")[which]
    fired = []
    c.on_fenced = lambda *a: fired.append(a)
    asyncio.run(poke(c))
    assert fired == [(type(c).__name__,)]


@pytest.mark.parametrize("status,detail", [(403, "not confirmed"), (403, "state is unverified"), (404, "bad token"),
                                           (500, "bad token")])
@pytest.mark.parametrize("which", [0, 1])
def test_other_refusals_and_errors_do_not_call_on_fenced(which, status, detail):
    c = clients(status, detail)[which]
    c.on_fenced = lambda *a: pytest.fail("fenced")
    asyncio.run(poke(c))


def test_no_hook_set_is_fine():
    asyncio.run(poke(clients(403, "bad token")[0]))


def test_a_replaced_token_mid_call_fences_the_real_worker_client_but_a_policy_refusal_does_not(tmp_path):
    h = lost_card_harness(tmp_path)
    fired = []
    h._real_client.on_fenced = lambda *a: fired.append(1)
    h.runner.run(h._real_client.get_state())
    h.runner.run(h._real_client.freeze_card("card-1"))  # a policy refusal: no confirmation heard
    assert fired == []
    assert h.app.state.watcher.redispatch(h.call_id, True)  # a new agent: this worker's token is replaced
    with pytest.raises(httpx.HTTPStatusError) as e:
        h.runner.run(h._real_client.get_state())
    assert e.value.response.status_code == 403 and fired == [1]


def test_the_entrypoint_shuts_the_job_down_once_when_fenced(monkeypatch):
    ctx = fake_job_ctx(monkeypatch)
    asyncio.run(agent.entrypoint(ctx))
    assert ctx.shutdown_reason is None
    assert len(ctx.clients) == 2 and all(c.on_fenced for c in ctx.clients)
    ctx.clients[0].on_fenced()
    assert ctx.shutdown_reason == "token replaced"
    ctx.shutdown_reason = None
    ctx.clients[1].on_fenced()  # the second client's 403 does not shut it down again
    assert ctx.shutdown_reason is None


@pytest.mark.parametrize("status,detail", [(403, "caller sid mismatch"), (403, "caller sid required"), (403, "forbidden"),
                                           (404, "call not found"), (409, "verification dropped"), (401, "bad token")])
def test_a_call_state_refusal_that_is_not_a_replaced_token_does_not_fence_through_memory(tmp_path, status, detail):
    from fastapi.testclient import TestClient

    from synapse.memory.app import HttpCallState, create_app
    handler = lambda request: httpx.Response(status, json={"detail": detail})  # noqa: E731
    app = create_app(HttpCallState("http://cs", transport=httpx.MockTransport(handler)), db_path=str(tmp_path / "m.db"))
    r = TestClient(app).get("/calls/c1/memory", params={"q": "x"}, headers={"Authorization": "Bearer t"})
    assert r.status_code == 403 and r.json()["detail"] != "bad token"
    ok = httpx.MockTransport(lambda request: httpx.Response(403, json={"detail": "bad token"}))
    app = create_app(HttpCallState("http://cs", transport=ok), db_path=str(tmp_path / "m2.db"))
    r = TestClient(app).get("/calls/c1/memory", params={"q": "x"}, headers={"Authorization": "Bearer t"})
    assert r.json()["detail"] == "bad token"  # a genuine replaced token still fences


def test_the_fenced_exit_logs_the_client_class_only(monkeypatch, caplog):
    ctx = fake_job_ctx(monkeypatch)
    asyncio.run(agent.entrypoint(ctx))
    with caplog.at_level(logging.WARNING):
        ctx.clients[1].on_fenced("MemoryClient")
    assert "token replaced (MemoryClient); leaving" in caplog.text
