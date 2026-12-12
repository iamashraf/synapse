"""The console's studio client presents the staff-gateway certificate (STUDIO_CLIENT_TLS_DIR), not the console-client one."""
import asyncio
import os
import secrets

import httpx
import pytest
from fastapi import FastAPI, Request

from synapse.console.__main__ import studio_client
from synapse.pki.spec import IDENTITIES, IdentitySpec
from synapse.studio.api.staff import GatewayStaff
from synapse.tls.asgi import Listener
from tests.tlsutil import NOW, LiveServer, make_pki

GATEWAY_SPEC = IdentitySpec("staff-gateway", client=True)


@pytest.fixture()
def studio(tmp_path, monkeypatch):
    monkeypatch.setitem(IDENTITIES, "staff-gateway", GATEWAY_SPEC)
    make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    app, staff = FastAPI(docs_url=None, redoc_url=None, openapi_url=None), GatewayStaff()

    @app.get("/who")
    def who(request: Request):
        s = staff.subject(request)
        return {"peer": request.scope["state"]["peer"], "role": s.role if s else None}

    listener = Listener("studio", "127.0.0.1", 0, live / "studio-server", True)
    with LiveServer(app, [listener], {"GET /who": frozenset({"*"})}) as live_server:
        yield live, f"https://127.0.0.1:{live_server.ports['studio']}"


def ask(env, url):
    async def go():
        c = studio_client({"CONSOLE_STUDIO_URL": url, "SYNAPSE_REQUIRE_TLS": "1", **env})
        async with c:
            return (await c.get("/who", headers={"x-synapse-staff": "adm-0001;admin;"}, extensions={"sni_hostname": "studio"})).json()
    return asyncio.run(go())


def test_gateway_cert_is_the_staff_gateway_peer(studio):
    live, url = studio
    assert ask({"STUDIO_CLIENT_TLS_DIR": str(live / "staff-gateway-client")}, url) == {"peer": "staff-gateway", "role": "admin"}


def test_console_client_cert_is_not_trusted_for_the_role(studio):
    live, url = studio
    assert ask({"STUDIO_CLIENT_TLS_DIR": str(live / "console-client")}, url) == {"peer": "console", "role": None}
    with pytest.raises(ValueError, match="STUDIO_CLIENT_TLS_DIR is required"):
        ask({"TLS_CLIENT_DIR": str(live / "console-client")}, url)


def test_missing_dir_fails_closed(studio, tmp_path):
    live, url = studio
    with pytest.raises(ValueError, match="missing"):
        ask({"STUDIO_CLIENT_TLS_DIR": str(tmp_path / "missing")}, url)


def test_unset_without_mtls_keeps_the_tls_client_dir_behaviour(studio, monkeypatch):
    live, url = studio
    monkeypatch.setenv("TLS_CLIENT_DIR", str(live / "console-client"))
    c = studio_client({"CONSOLE_STUDIO_URL": url})
    assert c is not None
    assert studio_client({}) is None


def _tok(tmp_path):
    t = secrets.token_hex(24)
    f = tmp_path / "gw"
    f.write_text(t + "\n")
    f.chmod(0o600)
    return t, str(f)


def test_plain_http_sends_the_gateway_bearer(tmp_path):
    t, f = _tok(tmp_path)
    c = studio_client({"CONSOLE_STUDIO_URL": "http://studio:8804", "CONSOLE_STUDIO_TOKEN_FILE": f})
    assert c.headers["authorization"] == f"Bearer {t}"
    assert "authorization" not in studio_client({"CONSOLE_STUDIO_URL": "http://studio:8804"}).headers


def test_https_never_carries_the_bearer(studio, tmp_path):
    live, url = studio
    _, f = _tok(tmp_path)
    c = studio_client({"CONSOLE_STUDIO_URL": url, "STUDIO_CLIENT_TLS_DIR": str(live / "staff-gateway-client"), "CONSOLE_STUDIO_TOKEN_FILE": f})
    assert "authorization" not in c.headers


def test_a_bad_token_file_fails_startup_without_the_token(tmp_path):
    t, f = _tok(tmp_path)
    os.chmod(f, 0o644)
    with pytest.raises(ValueError) as e:
        studio_client({"CONSOLE_STUDIO_URL": "http://studio:8804", "CONSOLE_STUDIO_TOKEN_FILE": f})
    assert t not in str(e.value)


def test_https_url_on_the_console_client_dir_still_never_carries_the_bearer(studio, tmp_path, monkeypatch):
    live, url = studio
    _, f = _tok(tmp_path)
    monkeypatch.setenv("TLS_CLIENT_DIR", str(live / "console-client"))
    c = studio_client({"CONSOLE_STUDIO_URL": url, "CONSOLE_STUDIO_TOKEN_FILE": f})
    assert "authorization" not in c.headers


def test_a_non_finite_stepup_time_is_no_subject():
    from types import SimpleNamespace
    staff = GatewayStaff()

    def subject(stepup):
        return staff.subject(SimpleNamespace(scope={"state": {"peer": "staff-gateway"}}, headers={"x-synapse-staff": f"adm-0001;admin;{stepup}"}))

    assert subject("1700000000").stepup_at == 1700000000.0
    assert subject("inf") is None and subject("nan") is None and subject("-inf") is None


@pytest.mark.parametrize("who,ok", [("adm-0001", True), ("agent-00031", True), ("alice", False), ("Adm-0001", False), ("adm-1", False),
                                    ("seed", False), ("improvement-loop", False), ("alice-0001", False)])
def test_only_a_staff_id_is_a_staff_subject_never_a_login_name_or_service_actor(who, ok):
    from types import SimpleNamespace
    s = GatewayStaff().subject(SimpleNamespace(scope={"state": {"peer": "staff-gateway"}}, headers={"x-synapse-staff": f"{who};admin;"}))
    assert (s is not None and s.user == who) == ok
