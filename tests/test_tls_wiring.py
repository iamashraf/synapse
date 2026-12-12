"""The services' TLS wiring: policy tables match the routes, the switch between plain http and TLS, and real listeners."""
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

import synapse.callstate.__main__ as callstate_main
import synapse.knowledge.__main__ as knowledge_main
import synapse.memory.__main__ as memory_main
from knowledge_fakes import FakeEmbedder, count_words, write
from synapse.pki.spec import AGENTS
from synapse.callstate.app import create_app as callstate_app
from synapse.knowledge import search
from synapse.knowledge.app import create_app as knowledge_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.memory.app import create_app as memory_app
from synapse.tls import switch
from synapse.tls.asgi import check_policy
from synapse.tls.policies import CALLSTATE, KNOWLEDGE, MEMORY
from tests.tlsutil import NOW, LiveServer, make_pki, raw_ctx

MAINS = (callstate_main, memory_main, knowledge_main)


class FakeDispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class FakeCallState:
    def get_state(self, call_id, token, caller_sid=""):
        raise PermissionError


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def knowledge_index(tmp_path, monkeypatch):
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs 15 pounds.")
    monkeypatch.setattr(search, "METHOD", "fused")
    return Index.build(load_corpus(tmp_path, count_words), FakeEmbedder())


@pytest.fixture
def no_tls_env(monkeypatch):
    for name in ("TLS_SERVER_DIR", "TLS_CLIENT_DIR", "SYNAPSE_REQUIRE_TLS", "SDK_DIST"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def pki(tmp_path):
    make_pki(tmp_path, NOW)
    return tmp_path / "live"


# policy


def test_every_route_has_a_policy_entry(tmp_path, knowledge_index, no_tls_env, monkeypatch):
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    monkeypatch.setenv("SDK_DIST", str(sdk))
    app = callstate_app(dispatcher=FakeDispatcher())
    check_policy(app, callstate_main.policy_for(app))  # the posture row is dropped while its route is absent
    check_policy(memory_app(FakeCallState(), str(tmp_path / "m.db")), MEMORY)
    check_policy(knowledge_app(index=knowledge_index, callstate=FakeCallState()), KNOWLEDGE)


def test_callstate_policy_covers_the_worker_reports():
    assert CALLSTATE["POST /calls/{call_id}/caller_joined"] == AGENTS
    assert CALLSTATE["POST /calls/{call_id}/closed"] == AGENTS


def test_apps_serve_no_docs_pages(tmp_path, knowledge_index, no_tls_env):
    for app in (callstate_app(dispatcher=FakeDispatcher()), memory_app(FakeCallState(), str(tmp_path / "m.db")),
                knowledge_app(index=knowledge_index, callstate=FakeCallState())):
        assert not {r.path for r in app.routes} & {"/docs", "/redoc", "/openapi.json"}


def test_callstate_healthz(no_tls_env):
    c = TestClient(callstate_app(dispatcher=FakeDispatcher()), base_url="http://127.0.0.1:8800")
    assert c.get("/healthz").json() == {"status": "ok"}


def test_policy_drops_a_mount_only_when_the_app_has_none(tmp_path, no_tls_env, monkeypatch):
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    monkeypatch.setenv("SDK_DIST", str(sdk))
    app = callstate_app(dispatcher=FakeDispatcher())
    with_sdk = callstate_main.policy_for(app)
    assert "MOUNT /sdk" in with_sdk
    check_policy(app, with_sdk)
    monkeypatch.delenv("SDK_DIST")
    app = callstate_app(dispatcher=FakeDispatcher())
    without = callstate_main.policy_for(app)
    assert "MOUNT /sdk" not in without and "MOUNT /" in without
    check_policy(app, without)
    assert "MOUNT /sdk" in CALLSTATE  # the shared table itself is untouched


def test_policy_for_still_refuses_a_route_without_an_entry(no_tls_env):
    app = callstate_app(dispatcher=FakeDispatcher())
    app.add_api_route("/extra", lambda: {}, methods=["GET"])
    with pytest.raises(ValueError, match="no entry"):
        check_policy(app, callstate_main.policy_for(app))


# the switch


def test_require_tls_reads_the_flag():
    assert switch.require_tls({"SYNAPSE_REQUIRE_TLS": "1"})
    assert not switch.require_tls({"SYNAPSE_REQUIRE_TLS": "0"}) and not switch.require_tls({})


@pytest.mark.parametrize("main", MAINS)
def test_mains_import_without_serving_and_legacy_has_no_tls_listeners(main, no_tls_env):
    assert main.build_listeners() == []


@pytest.mark.parametrize("main", MAINS)
def test_require_tls_without_a_folder_is_refused(main, no_tls_env, monkeypatch):
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError, match="TLS_SERVER_DIR is required"):
        main.build_listeners()


@pytest.mark.parametrize("main", MAINS)
def test_a_missing_folder_stops_startup(main, no_tls_env, monkeypatch, tmp_path):
    monkeypatch.setenv("TLS_SERVER_DIR", str(tmp_path / "missing"))
    monkeypatch.setenv("TLS_CLIENT_DIR", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="missing"):
        main.build_listeners()


@pytest.mark.parametrize("main", (memory_main, knowledge_main))
def test_services_that_call_others_need_a_client_folder(main, no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "memory-server"))
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR is required"):
        main.build_listeners()


def test_callstate_needs_no_client_folder(no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "callstate-server"))
    browser, internal = callstate_main.build_listeners()
    assert (browser.name, browser.port, browser.require_client_cert, browser.anonymous) == ("browser", 8800, False, "browser")
    assert (internal.name, internal.port, internal.require_client_cert, internal.anonymous) == ("internal", 8803, True, None)
    monkeypatch.setenv("CALLSTATE_PORT", "9000")
    monkeypatch.setenv("CALLSTATE_INTERNAL_PORT", "9003")
    assert [l.port for l in callstate_main.build_listeners()] == [9000, 9003]


@pytest.mark.parametrize("main,folder,port", [(memory_main, "memory-server", 8801), (knowledge_main, "knowledge-server", 8802)])
def test_memory_and_knowledge_listen_with_mtls(main, folder, port, no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / folder))
    monkeypatch.setenv("TLS_CLIENT_DIR", str(pki / "agent-client"))
    (l,) = main.build_listeners()
    assert (l.port, l.require_client_cert, l.anonymous, l.folder) == (port, True, None, pki / folder)


def test_legacy_main_still_serves_plain_http(no_tls_env, monkeypatch):
    seen = {}
    monkeypatch.setattr(callstate_main, "create_app", lambda strict_identity: seen.update(strict=strict_identity) or "app")
    monkeypatch.setattr(callstate_main, "serve", lambda app, host, port: seen.update(app=app, host=host, port=port))
    callstate_main.main()
    assert seen == {"app": "app", "host": "127.0.0.1", "port": 8800, "strict": False}  # plain HTTP stays lenient


# Host and Origin


def post_call(app, host, origin):
    return TestClient(app, base_url=f"http://{host}").post("/calls", headers={"Origin": origin}).status_code


def test_legacy_host_and_origin_are_unchanged(no_tls_env):
    app = callstate_app(dispatcher=FakeDispatcher())
    assert post_call(app, "127.0.0.1:8800", "http://127.0.0.1:8800") == 200
    assert post_call(app, "call.localhost:8800", "http://127.0.0.1:8800") == 403
    assert post_call(app, "127.0.0.1:8800", "https://call.localhost:8800") == 403
    assert post_call(app, "callstate:8803", "http://127.0.0.1:8800") == 403


def test_tls_mode_accepts_the_browser_and_internal_names(no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "callstate-server"))
    monkeypatch.setenv("MAX_CALLS_PER_CLIENT", "20")   # one test client makes every call here
    app = callstate_app(dispatcher=FakeDispatcher())
    assert post_call(app, "call.localhost:8800", "https://call.localhost:8800") == 200
    assert post_call(app, "127.0.0.1:8800", "https://127.0.0.1:8800") == 200
    assert post_call(app, "callstate:8803", "https://call.localhost:8800") == 200
    assert post_call(app, "127.0.0.1:8803", "https://call.localhost:8800") == 200
    assert post_call(app, "call.localhost:9999", "https://call.localhost:8800") == 403   # whole header: the port counts
    assert post_call(app, "evil.example:8800", "https://call.localhost:8800") == 403
    assert post_call(app, "call.localhost:8800", "https://evil.example:8800") == 403
    assert post_call(app, "call.localhost:8800", "https://call.localhost:9999") == 403


def test_env_overrides_still_win_in_tls_mode(no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "callstate-server"))
    monkeypatch.setenv("CALL_ALLOWED_HOSTS", "only.example:1")
    monkeypatch.setenv("CALL_ALLOWED_ORIGINS", "https://only.example:1")
    app = callstate_app(dispatcher=FakeDispatcher())
    assert post_call(app, "only.example:1", "https://only.example:1") == 200
    assert post_call(app, "call.localhost:8800", "https://call.localhost:8800") == 403


# real listeners


@pytest.fixture
def live(no_tls_env, monkeypatch, pki, tmp_path):
    browser_port, internal_port = free_port(), free_port()
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "callstate-server"))
    monkeypatch.setenv("CALLSTATE_PORT", str(browser_port))
    monkeypatch.setenv("CALLSTATE_INTERNAL_PORT", str(internal_port))
    app = callstate_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "s.db"))
    with LiveServer(app, callstate_main.build_listeners(), callstate_main.policy_for(app)):
        yield pki, browser_port, internal_port


def request(pki, port, method, path, client, *, headers=None, **kw):
    with httpx.Client(verify=raw_ctx(pki, client), timeout=10) as c:
        return c.request(method, f"https://127.0.0.1:{port}{path}", headers=headers, extensions={"sni_hostname": "callstate"}, **kw)


def test_callstate_browser_listener(live):
    pki, bport, _ = live
    page = {"Host": f"call.localhost:{bport}", "Origin": f"https://call.localhost:{bport}"}
    assert request(pki, bport, "POST", "/calls", None, headers=page).status_code == 200
    r = request(pki, bport, "GET", "/calls/x/state", None, headers=page)
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}
    assert request(pki, bport, "GET", "/", None, headers=page).status_code == 200   # the call page mount is the browser's


def test_callstate_wrong_host_gets_403_from_the_host_check(live):
    pki, bport, _ = live
    r = request(pki, bport, "POST", "/calls", None, headers={"Host": "evil.example", "Origin": f"https://call.localhost:{bport}"})
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}


def test_callstate_internal_listener_by_identity(live):
    pki, _, iport = live
    assert request(pki, iport, "GET", "/calls/x/state", "memory-client").status_code == 404   # past the policy, unknown call
    r = request(pki, iport, "POST", "/calls/x/handoff", "memory-client", json={"to": "lost_card"})
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}
    for path, body in (("caller_joined", {"sid": "PA_x"}), ("closed", None)):
        assert request(pki, iport, "POST", f"/calls/x/{path}", "agent-client", json=body).status_code == 404, path   # the handler's, not the policy's
        assert request(pki, iport, "POST", f"/calls/x/{path}", "memory-client", json=body).status_code == 403, path


def test_callstate_internal_listener_needs_a_client_certificate(live):
    pki, _, iport = live
    with pytest.raises(httpx.TransportError):
        request(pki, iport, "GET", "/calls/x/state", None)


# the switch accepts only unset, "0" or "1"

@pytest.mark.parametrize("value", ["true", "yes", "1 ", "2", ""])
def test_require_tls_rejects_any_other_value(value):
    with pytest.raises(ValueError, match="SYNAPSE_REQUIRE_TLS"):
        switch.require_tls({"SYNAPSE_REQUIRE_TLS": value})


# call-state dispatches to LiveKit, so it needs the client folder when that hop is https or the switch is on

def test_callstate_needs_a_client_folder_for_an_https_livekit(no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "callstate-server"))
    monkeypatch.setenv("LIVEKIT_URL", "https://livekit:9980")
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR is required"):
        callstate_main.build_listeners()
    monkeypatch.setenv("TLS_CLIENT_DIR", str(pki / "agent-client"))
    assert len(callstate_main.build_listeners()) == 2


def test_callstate_needs_a_client_folder_under_the_switch(no_tls_env, monkeypatch, pki):
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "callstate-server"))
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR is required"):
        callstate_main.build_listeners()
    monkeypatch.setenv("TLS_CLIENT_DIR", str(pki / "agent-client"))
    assert len(callstate_main.build_listeners()) == 2


def test_callstate_plain_legacy_start_needs_no_client_folder(no_tls_env, monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "http://livekit:7880")
    assert callstate_main.build_listeners() == []
