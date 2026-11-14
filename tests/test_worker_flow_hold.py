"""CallStateClient.flow_hold: report a hold to call-state; never raises."""
import asyncio

import httpx

from synapse.workers.common import CallStateClient


def client(handler):
    return CallStateClient("c1", "tok", agent="front_door", base_url="http://x", transport=httpx.MockTransport(handler))


def test_a_204_is_true_and_the_request_carries_the_reason_and_the_token():
    seen = []
    c = client(lambda r: (seen.append(r), httpx.Response(204))[1])
    assert asyncio.run(c.flow_hold("hold_limit")) is True
    r = seen[0]
    assert (r.method, r.url.path, r.read()) == ("POST", "/calls/c1/flow/hold", b'{"reason":"hold_limit"}')
    assert r.headers["Authorization"] == "Bearer tok"


def test_any_failure_is_false_and_never_raises():
    def boom(r):
        raise httpx.ConnectError("down")
    for handler in (boom, lambda r: httpx.Response(409), lambda r: httpx.Response(422), lambda r: httpx.Response(500),
                    lambda r: httpx.Response(200, json={})):
        assert asyncio.run(client(handler).flow_hold("hold_limit")) is False


def test_flow_and_transcript_requests_carry_the_callers_sid():
    seen = []
    c = client(lambda r: (seen.append(r), httpx.Response(204 if r.method == "POST" and r.url.path.endswith(("hold", "transcript")) else 200, json={}))[1])
    c.caller_sid = "PA_1"
    asyncio.run(c.flow_hold("hold_limit"))
    asyncio.run(c.transcript("caller", "hi"))
    asyncio.run(c.get_flow())
    asyncio.run(c.get_flow_graph())
    asyncio.run(c.flow_turn())
    asyncio.run(c.flow_event("yes", "s", 0))
    asyncio.run(c.flow_entered("s"))
    asyncio.run(c.flow_spoken("s", False, 1))
    assert len(seen) == 8 and all(r.headers.get("X-Caller-Sid") == "PA_1" for r in seen)
