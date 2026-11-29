"""The studio serves mutual TLS under the flag and fails closed; the assistant is a client-certificate client of it."""
import httpx
import pytest

import synapse.studio.__main__ as studio_main
from synapse.studio.service import build_service, tls_policy
from test_studio_api_foundation import Chain
from tests.test_tls_wiring import free_port, no_tls_env, pki  # noqa: F401  (fixtures)
from tests.tlsutil import LiveServer, raw_ctx


def test_listener_requires_a_client_certificate(no_tls_env, monkeypatch, pki):  # noqa: F811
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "studio-server"))
    (l,) = studio_main.build_listeners()
    assert (l.port, l.require_client_cert, l.anonymous, l.folder) == (8804, True, None, pki / "studio-server")


def test_require_tls_without_a_folder_fails_closed(no_tls_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError, match="TLS_SERVER_DIR is required"):
        studio_main.build_listeners()


@pytest.fixture
def live(no_tls_env, monkeypatch, pki, tmp_path):  # noqa: F811
    monkeypatch.setenv("TLS_SERVER_DIR", str(pki / "studio-server"))
    port = free_port()
    monkeypatch.setenv("STUDIO_PORT", str(port))
    monkeypatch.setenv("STUDIO_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("STUDIO_OWNER_OS_USER", "user")
    app = build_service(chain=Chain(), port=port)
    ls = studio_main.build_listeners()
    with LiveServer(app, ls, tls_policy()):
        yield pki, ls[0].port


def get(pki, port, client, path="/healthz"):
    with httpx.Client(verify=raw_ctx(pki, client), timeout=10) as c:
        return c.get(f"https://127.0.0.1:{port}{path}", extensions={"sni_hostname": "studio"})


def test_studio_assistant_certificate_is_served(live):
    pki, port = live
    assert get(pki, port, "studio-assistant-client").status_code == 200


def test_a_client_without_a_certificate_cannot_connect(live):
    pki, port = live
    with pytest.raises(httpx.TransportError):
        get(pki, port, None)


def test_a_non_gateway_certificate_gets_no_staff_route(live):
    pki, port = live
    r = get(pki, port, "console-client", "/internal/studio/v1/assistant/status")
    assert r.status_code == 403, r.status_code


def test_only_the_owner_cli_certificate_reaches_cosign(live):
    pki, port = live
    body = {"kind": "agent", "name": "a_one", "version": "v001", "sha": "d" * 64}

    def post(client):
        with httpx.Client(verify=raw_ctx(pki, client), timeout=10) as c:
            return c.post(f"https://127.0.0.1:{port}/internal/studio/v1/cosign", json=body,
                          extensions={"sni_hostname": "studio"})
    r = post("owner-cli-client")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", r.text  # past the policy, into the store
    for client in ("studio-assistant-client", "console-client", "staff-gateway-client"):
        assert post(client).status_code == 403, client
