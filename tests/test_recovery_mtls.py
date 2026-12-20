import http.client
import json
import ssl
import threading
from datetime import datetime, timezone

import pytest

from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES
from synapse.pki.store import write_identity
from synapse.recovery.execute import Outcome
from synapse.recovery.server import Deps, make_server
from synapse.tls.files import client_context

NOW = datetime.now(timezone.utc).replace(microsecond=0)


class Runner:
    def run(self, argv, timeout):
        return 1, ""


@pytest.fixture
def gate(tmp_path):
    ca = LocalCA.create(tmp_path / "ca", NOW)
    live = tmp_path / "live"
    for name, role in [("recovery", "server"), ("recovery-agent", "client"), ("ops", "client")]:
        write_identity(live, f"{name}-{role}", ca.issue(IDENTITIES[name], role, NOW))
    write_identity(live, "agent-otherca-client", LocalCA.create(tmp_path / "other", NOW).issue(IDENTITIES["recovery-agent"], "client", NOW))
    deps = Deps(Runner(), lambda: 1_000_000.0, tmp_path / "policy.json", tmp_path / "STOP", None,
                lambda s, d: Outcome(True, 0, None, False), True)
    srv = make_server(live / "recovery-server", 0, deps)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], live, ca, srv
    srv.shutdown()
    srv.server_close()


def call(port, live, folder, method="GET", path="/v1/health", body=None):
    if folder:
        ctx = client_context(live / folder, trust=live / "recovery-agent-client" / "ca.crt")
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(live / "recovery-agent-client" / "ca.crt"))
    c = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=5)
    try:
        c.request(method, path, json.dumps(body) if body else None)
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def test_recovery_agent_reads_health(gate):
    port, live, *_ = gate
    code, body = call(port, live, "recovery-agent-client")
    assert code == 200 and [x["name"] for x in body["services"]] == ["knowledge"]


def test_recovery_agent_can_post_recover(gate):
    port, live, *_ = gate
    code, body = call(port, live, "recovery-agent-client", "POST", "/v1/recover", {"service": "demo-x", "reason_code": "latency"})
    assert (code, body["error"]) == (403, "service_not_allowed")


def test_other_ca_identity_is_403_on_health_and_recover(gate):
    port, live, *_ = gate
    assert call(port, live, "ops-client") == (403, {"ok": False, "error": "forbidden_identity"})
    body = {"service": "knowledge", "reason_code": "latency"}
    assert call(port, live, "ops-client", "POST", "/v1/recover", body) == (403, {"ok": False, "error": "forbidden_identity"})


@pytest.mark.parametrize("folder", ["agent-otherca-client", None])
def test_foreign_ca_and_no_certificate_fail_the_handshake(gate, folder):
    port, live, *_ = gate
    with pytest.raises((ssl.SSLError, OSError, http.client.HTTPException)):
        call(port, live, folder)


def test_renewed_server_certificate_is_picked_up_without_restart(gate):
    port, live, ca, srv = gate
    before = srv._seen
    write_identity(live, "recovery-server", ca.issue(IDENTITIES["recovery"], "server", NOW))
    assert call(port, live, "recovery-agent-client")[0] == 200
    assert srv._seen != before
