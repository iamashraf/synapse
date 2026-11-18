"""A worker whose token was replaced leaves: a 403 "bad token" from call-state or memory shuts the job down. A policy
refusal is also a 403 but has another detail and changes nothing."""
import asyncio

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
    c.on_fenced = lambda: fired.append(1)
    asyncio.run(poke(c))
    assert fired == [1]


@pytest.mark.parametrize("status,detail", [(403, "not confirmed"), (403, "state is unverified"), (404, "bad token"),
                                           (500, "bad token")])
@pytest.mark.parametrize("which", [0, 1])
def test_other_refusals_and_errors_do_not_call_on_fenced(which, status, detail):
    c = clients(status, detail)[which]
    c.on_fenced = lambda: pytest.fail("fenced")
    asyncio.run(poke(c))


def test_no_hook_set_is_fine():
    asyncio.run(poke(clients(403, "bad token")[0]))


def test_a_replaced_token_mid_call_fences_the_real_worker_client_but_a_policy_refusal_does_not(tmp_path):
    h = lost_card_harness(tmp_path)
    fired = []
    h._real_client.on_fenced = lambda: fired.append(1)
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
