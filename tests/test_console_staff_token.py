"""The shared staff secret on every call-state request, and what the gateway says when it is absent or refused."""
import json
import logging

import pytest

from console_fixtures import CALL, SECRET, FakeCallState, staff_env, staff_file
from synapse.console.callstate_client import STAFF_SECRET_HEADER, CallStateDown, NotConfigured

import asyncio


def codes(r):
    return r.json()["error"]["code"]


def test_the_header_name_is_one_constant():
    assert STAFF_SECRET_HEADER == "X-Staff-Token"


def test_every_call_state_request_carries_the_secret_only_to_its_own_host(tmp_path):
    cs = FakeCallState()
    cs.start(CALL)
    env = staff_env(tmp_path, cs, staff_file(tmp_path))
    c = env.client
    for coro in (c.list_calls("live"), c.get_call(CALL), c.events(None), c.reload_flows(), c.adopted()):
        asyncio.run(coro)
    assert len(cs.seen) == 5 and all(h == SECRET and host == "callstate.test" for host, h in cs.seen)


def test_a_request_without_the_header_fails_at_the_fake(tmp_path):
    import httpx
    cs = FakeCallState()
    r = asyncio.run(httpx.AsyncClient(base_url="http://x", transport=cs.transport()).get("/staff/calls"))
    assert r.status_code == 401


@pytest.mark.parametrize("make", [
    lambda tmp: None,                                                  # not set
    lambda tmp: str(tmp / "absent"),                                   # missing
    lambda tmp: staff_file(tmp, "short"),                              # under 32 characters
    lambda tmp: staff_file(tmp, "x" * 40, mode=0o644),                 # wrong mode
    lambda tmp: staff_file(tmp, ""),                                   # empty
])
def test_no_usable_token_starts_the_gateway_and_answers_not_configured(tmp_path, make, caplog):
    caplog.set_level(logging.INFO)
    cs = FakeCallState()
    cs.start(CALL)
    env = staff_env(tmp_path, cs, make(tmp_path))
    assert env.sup.get("/api/health").status_code == 200
    for url in ("/api/calls", f"/api/calls/{CALL}"):
        r = env.sup.get(url)
        assert r.status_code == 503 and codes(r) == "not_configured"
        assert "not configured" in r.json()["error"]["message"].lower() and str(tmp_path) not in r.text
    assert cs.seen == [] and str(tmp_path) not in caplog.text
    assert any("staff_token" in rec.message for rec in caplog.records)  # one startup line


def test_not_configured_stream_says_so(tmp_path):
    from test_console_events import sse
    env = staff_env(tmp_path, FakeCallState(), None)
    r = sse(env, env.sup, after=0.35)
    assert r.status_code == 200 and ": not configured" in r.text


@pytest.mark.parametrize("status,code", [(401, "not_configured"), (403, "not_configured"), (503, "dependency_down"),
                                         (500, "dependency_down")])
def test_upstream_status_mapping_never_reaches_the_browser_as_401(tmp_path, status, code):
    cs = FakeCallState()
    env = staff_env(tmp_path, cs, staff_file(tmp_path), status=status)
    for url in ("/api/calls", f"/api/calls/{CALL}"):
        r = env.sup.get(url)
        assert r.status_code == 503 and codes(r) == code, url
    assert env.sup.get("/api/me").status_code == 200  # the user is still signed in


def test_a_rotated_secret_is_read_again_once_after_a_401(tmp_path):
    cs = FakeCallState()
    path = staff_file(tmp_path, "old_" + "a" * 40)
    env = staff_env(tmp_path, cs, path, secret=SECRET)
    assert env.sup.get("/api/calls").status_code == 503
    staff_file(tmp_path, SECRET)  # rotated in place
    n = len(cs.seen)
    assert env.sup.get("/api/calls").status_code == 200 and len(cs.seen) - n == 2  # the 401, the re-read, one retry


def test_the_secret_appears_nowhere(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    texts = []
    for variant in ("ok", "403", "503", "missing"):
        cs = FakeCallState()
        cs.scenario(CALL)
        d = tmp_path / variant
        d.mkdir()
        env = staff_env(d, cs, None if variant == "missing" else staff_file(d),
                        status=int(variant) if variant.isdigit() else None)
        for url in ("/api/calls?state=all", f"/api/calls/{CALL}", "/api/health", "/api/me"):
            r = env.sup.get(url)
            texts += [r.text, str(dict(r.headers))]
        asyncio.run(env.app.state.hub.poll_once())
        texts.append(json.dumps(env.audit.rows))
    texts.append(caplog.text)
    assert all(SECRET not in t for t in texts)
    from synapse.console.__main__ import _render
    assert SECRET not in _render()
