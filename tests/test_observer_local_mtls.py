"""The observers under SYNAPSE_MODEL_PROFILE=local with mutual TLS: the real call-state app on its mTLS listeners, the real
observer entry point with its own client certificate, and the local profile's model path (an openai-compatible entry on
loopback, the fake server standing in for Ollama). A turn is scored, the writes land, and Explain shows the observers
running. With another service's certificate the policy still refuses every write, and Explain still says not running."""
import asyncio
import json
import os
import socket

import httpx
import pytest

import statedb
from fake_openai_server import FakeOpenAI, Text
from synapse.callstate import __main__ as callstate_main
from synapse.callstate.app import create_app
from synapse.console.explain_api import observer_view
from synapse.control import __main__ as observer_main
from synapse.providers import registry as provider_registry
from synapse.providers.capabilities import ProbeRecord
from tests.tlsutil import NOW, LiveServer, make_pki, raw_ctx

pytestmark = pytest.mark.slow  # live mTLS listeners
STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
REPLIES = {"SentimentOut": {"label": "angry", "reason": "raised voice"}, "GuardOut": {"risk": "none", "reason": "benign"},
           "QualityOut": {"on_policy": True, "grounded": True, "progressed": True, "reason": "fine"},
           "SupervisorOut": {"action": "none", "reason": "fine"}}


class Ollama(FakeOpenAI):
    """Answers each observer's JSON-schema request with a valid reply for that schema, whatever order the lanes ask in."""

    def _default_step(self, body):
        name = ((body.get("response_format") or {}).get("json_schema") or {}).get("name")
        return Text(json.dumps(REPLIES[name])) if name in REPLIES else super()._default_step(body)


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def stack(tmp_path, monkeypatch):
    """call-state in TLS mode with one call that has a caller line and an agent line; the local provider file on the fake."""
    for k in ("TLS_CLIENT_DIR", "SYNAPSE_REQUIRE_TLS", "SYNAPSE_MODEL_RELAY", "OBSERVER_SPEND_FILE", "OBSERVER_INTERVENTIONS"):
        monkeypatch.delenv(k, raising=False)
    make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    staff = tmp_path / "staff"
    staff.write_text(STAFF + "\n")
    os.chmod(staff, 0o600)
    bport, iport = free_port(), free_port()
    monkeypatch.setenv("TLS_SERVER_DIR", str(live / "callstate-server"))
    monkeypatch.setenv("CALLSTATE_PORT", str(bport))
    monkeypatch.setenv("CALLSTATE_INTERNAL_PORT", str(iport))
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(staff))
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "s.db"))
    with Ollama() as model, LiveServer(app, callstate_main.build_listeners(), callstate_main.policy_for(app)):
        providers = tmp_path / "providers.local.toml"
        providers.write_text(f'default = "t2"\n[policy]\nprofile = "local"\n[providers.t2]\nkind = "openai-compatible"\n'
                             f'model = "llama3.1:8b"\nbase_url = "{model.base_url}"\nprices = "free"\nforced_tool_via = "response_format"\n'
                             'capabilities = { usage = "exact" }\n[roles.observer]\nprovider = "t2"\nretries = 0\n'
                             '[roles.supervisor]\nprovider = "t2"\n')
        monkeypatch.setenv("SYNAPSE_MODEL_PROFILE", "local")
        monkeypatch.setenv("SYNAPSE_PROVIDERS_FILE", str(providers))
        # the fake server's probe result: the real one is a file under the repo's results/, absent on a clean checkout
        monkeypatch.setattr(provider_registry, "read_probe", lambda name, entry, root: ProbeRecord(
            name, entry.model, "", "", checks={"forced_tool": True}, passed=True))

        def call(method, port, path, client, **kw):
            with httpx.Client(verify=raw_ctx(live, client), timeout=10) as c:
                return c.request(method, f"https://127.0.0.1:{port}{path}", extensions={"sni_hostname": "callstate"}, **kw)
        page = {"Host": f"call.localhost:{bport}", "Origin": f"https://call.localhost:{bport}"}
        cid = call("POST", bport, "/calls", None, headers=page).json()["call_id"]
        worker = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first", "X-Synapse-Agent": "front_door"}
        assert call("POST", iport, f"/calls/{cid}/caller_joined", "agent-client", json={"sid": "PA_first"}, headers=worker).status_code == 200
        def speak():  # the feed's first read starts at the newest row, so the lines are said once the observer reads it
            for seq, who, text in ((1, "caller", "I am furious, my card is gone"), (2, "agent", "I have frozen the card for you.")):
                r = call("POST", iport, f"/calls/{cid}/transcript", "agent-client", json={"who": who, "text": text, "seq": seq},
                         headers=worker)
                assert r.status_code in (200, 204), r.text
        monkeypatch.setenv("CALLSTATE_URL", f"https://127.0.0.1:{iport}")
        monkeypatch.setattr(observer_main.otel, "setup", lambda name: None)

        def explain():
            h = {"X-Staff-Token": STAFF}
            view = call("GET", iport, f"/staff/calls/{cid}", "console-client", headers=h).json()
            found = call("GET", iport, f"/staff/calls/{cid}/explain", "console-client", headers=h).json()
            rows, _, _, _ = observer_view(view, found)
            return {r["observer"]: r["state"] for r in rows}, found
        yield live, model, explain, speak


def run_observer(explain, speak, done, seconds=20.0):
    """The observer's real entry point; the call's lines are said once it reads the feed. Runs until `done(states)` holds or
    the time runs out, and returns the last Explain read."""
    async def go():
        task = asyncio.create_task(observer_main.main())
        try:
            await asyncio.sleep(1.5)  # past the first feed read (it polls every second)
            await asyncio.to_thread(speak)
            for _ in range(int(seconds / 0.25)):
                await asyncio.sleep(0.25)
                got = await asyncio.to_thread(explain)
                if done(got[0]):
                    return got
            return got
        finally:
            task.cancel()
    return asyncio.run(go())


NONE = {"guard": "not_running", "sentiment": "not_running", "quality": "not_running", "reviewer": "idle"}


def test_with_no_observer_running_explain_says_not_running(stack):
    _, model, explain, speak = stack
    speak()
    assert explain()[0] == NONE and model.requests == []


def test_local_observers_score_a_turn_and_show_running_under_mtls(stack, monkeypatch, tmp_path):
    live, model, explain, speak = stack
    monkeypatch.setenv("TLS_CLIENT_DIR", str(live / "observer-client"))
    states, found = run_observer(explain, speak, lambda s: all(s[n] == "ok" for n in ("guard", "sentiment", "quality")))
    assert states == {"guard": "ok", "sentiment": "ok", "quality": "ok", "reviewer": "idle"}, states
    names = {r["response_format"]["json_schema"]["name"] for r in model.requests if "response_format" in r}
    assert {"SentimentOut", "GuardOut", "QualityOut"} <= names  # the local entry was called, once per observer at least
    assert all(r["model"] == "llama3.1:8b" for r in model.requests)
    with statedb.open_db(tmp_path / "s.db") as db:  # the signal write landed: the sentiment model's label, on the caller's line
        signals = [json.loads(d) for (d,) in db.execute("SELECT data FROM call_events WHERE kind = 'call.signal'")]
    assert {(x["name"], x["value"], x["turn"]) for x in signals} >= {("sentiment", "angry", 1)}, signals


def test_another_services_certificate_still_gets_403_and_explain_says_not_running(stack, monkeypatch):
    live, model, explain, speak = stack
    monkeypatch.setenv("TLS_CLIENT_DIR", str(live / "agent-client"))
    states, _ = run_observer(explain, speak, lambda s: False, seconds=4.0)
    assert states == NONE, states
    # refused at the feed: no observer call is spent on a write that cannot land; the one start-up warm call is all
    assert [r["max_tokens"] for r in model.requests] == [1] and "response_format" not in model.requests[0]
