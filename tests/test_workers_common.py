"""CallStateClient error replies: a proxy's or gateway's non-JSON body is a refusal or a plain error, never a JSONDecodeError."""
import asyncio

import httpx
import pytest

from synapse.workers.common import CallStateClient, _detail


@pytest.mark.parametrize("body,out", [(b"<html>bad gateway</html>", {}), (b"[1]", {}), (b"", {}), (b'{"detail": "x"}', {"detail": "x"})])
def test_detail_is_an_object_or_empty(body, out):
    assert _detail(httpx.Response(403, content=body)) == out


@pytest.mark.parametrize("status,want", [(403, {"refused": "refused"}), (409, "raises")])
def test_an_html_error_page_is_a_refusal_not_a_decode_error(status, want):
    def handler(request):
        return httpx.Response(status, content=b"<html>proxy</html>")
    client = CallStateClient.__new__(CallStateClient)
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://cs")
    client.call_id, client.caller_sid, client.guard_unsent = "c1", None, False

    async def go():
        if want == "raises":
            with pytest.raises(httpx.HTTPStatusError):
                await client._action("x")
        else:
            assert await client._action("x") == want
    asyncio.run(go())
