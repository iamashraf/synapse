"""The write identity of a provider entry: a second client certificate (knowledge-ingest) for writes, the read one (knowledge) for reads, and a start
that refuses a write path without its own certificate. The wire test uses a real mTLS server on an ephemeral port and reads the peer's SAN."""
import asyncio
import json
import shutil
import ssl
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from tlsutil import NOW, _files

from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.router import from_file
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES
from synapse.pki.store import write_identity
from synapse.providers.secrets import ConfigError

NAME = "host.containers.internal"
READ_SAN, WRITE_SAN = "spiffe://synapse.internal/knowledge", "spiffe://synapse.internal/knowledge-ingest"

FILE = """
[providers.p]
url = "https://localhost:{port}"
secret_file = "{read}"
write_secret_file = "{write}"
server_name = "host.containers.internal"
judges = true
{extra}

[[route]]
primary = "p"
"""


@pytest.fixture
def pki(tmp_path, monkeypatch):
    ca = LocalCA.create(tmp_path / "ca", NOW)
    live = tmp_path / "live"
    write_identity(live, "knowledge-client", ca.issue(IDENTITIES["knowledge"], "client", NOW))
    write_identity(live, "knowledge-ingest-client", ca.issue(IDENTITIES["knowledge-ingest"], "client", NOW))
    monkeypatch.setenv("TLS_CLIENT_DIR", str(live / "knowledge-client"))
    return ca, live


def grounding(tmp_path, live, port=9, extra=None):
    for n, v in (("read", "read-token"), ("write", "write-token")):
        (tmp_path / n).write_text(v)
        (tmp_path / n).chmod(0o600)
    extra = f'write_tls_dir = "{live / "knowledge-ingest-client"}"' if extra is None else extra
    (tmp_path / "grounding.toml").write_text(FILE.format(port=port, read=tmp_path / "read", write=tmp_path / "write", extra=extra))
    return {"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml"), "TLS_CLIENT_DIR": str(live / "knowledge-client")}


def test_an_https_entry_with_a_write_token_and_its_own_certificate_gets_a_write_client(pki, tmp_path):
    _, live = pki
    assert isinstance(from_file(env=grounding(tmp_path, live)).providers["p"].ingest, IngestClient)


def test_an_https_entry_with_a_write_token_and_no_write_certificate_stops_the_start(pki, tmp_path):
    _, live = pki
    with pytest.raises(ConfigError, match="providers.p.*write_tls_dir"):
        from_file(env=grounding(tmp_path, live, extra=" "))


def test_a_write_certificate_folder_that_lacks_a_file_stops_the_start(pki, tmp_path):
    _, live = pki
    (live / "knowledge-ingest-client" / "tls.key").unlink()
    with pytest.raises(ConfigError, match="providers.p.*tls.key"):
        from_file(env=grounding(tmp_path, live))


def test_the_read_certificate_as_the_write_certificate_stops_the_start(pki, tmp_path):
    _, live = pki
    with pytest.raises(ConfigError, match="same certificate or key as the read"):
        from_file(env=grounding(tmp_path, live, extra=f'write_tls_dir = "{live / "knowledge-client"}"'))
    shutil.copytree(live / "knowledge-client", live / "copy")   # a copy of the read identity is the read identity
    with pytest.raises(ConfigError, match="same certificate or key as the read"):
        from_file(env=grounding(tmp_path, live, extra=f'write_tls_dir = "{live / "copy"}"'))


def test_an_older_read_certificate_as_the_write_certificate_stops_the_start(pki, tmp_path):
    """Not a copy of today's read files: an earlier knowledge certificate has other bytes but the read SAN, so the provider would see the read identity."""
    ca, live = pki
    write_identity(live, "older", ca.issue(IDENTITIES["knowledge"], "client", NOW))
    with pytest.raises(ConfigError, match="providers.p.*knowledge-ingest"):
        from_file(env=grounding(tmp_path, live, extra=f'write_tls_dir = "{live / "older"}"'))


def test_any_other_identity_as_the_write_certificate_stops_the_start(pki, tmp_path):
    ca, live = pki
    write_identity(live, "other", ca.issue(IDENTITIES["e2e"], "client", NOW))
    with pytest.raises(ConfigError, match="providers.p.*knowledge-ingest"):
        from_file(env=grounding(tmp_path, live, extra=f'write_tls_dir = "{live / "other"}"'))


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_a_write_key_other_users_can_read_stops_the_start_without_printing_it(pki, tmp_path, mode):
    _, live = pki
    key = live / "knowledge-ingest-client" / "tls.key"
    secret = key.read_text().splitlines()[1]
    key.chmod(mode)
    with pytest.raises(ConfigError, match="providers.p.*tls.key.*owner") as e:
        from_file(env=grounding(tmp_path, live))
    assert secret not in str(e.value)
    key.chmod(0o400)   # stricter is fine
    assert isinstance(from_file(env=grounding(tmp_path, live)).providers["p"].ingest, IngestClient)


def test_a_run_that_only_reads_ignores_write_fields_that_point_nowhere(pki, tmp_path):
    """scripts/eval_gate.py searches only: a host file whose write certificate is not issued yet must not stop it. Writing still refuses."""
    _, live = pki
    env = grounding(tmp_path, live, extra=f'write_tls_dir = "{tmp_path / "nowhere"}"')
    assert from_file(env=env, ingest=False).providers["p"].ingest is None
    with pytest.raises(ConfigError, match="write_tls_dir has no"):
        from_file(env=env)


def test_relative_write_paths_are_read_from_the_repo_root_like_the_read_token(pki, tmp_path, monkeypatch):
    _, live = pki
    monkeypatch.setattr("synapse.knowledge.ground.router.REPO_ROOT", tmp_path)
    env = grounding(tmp_path, live, extra='write_tls_dir = "live/knowledge-ingest-client"')
    text = (tmp_path / "grounding.toml").read_text().replace(str(tmp_path / "read"), "read").replace(str(tmp_path / "write"), "write")
    (tmp_path / "grounding.toml").write_text(text)
    monkeypatch.chdir("/")   # not the repo root, not the folder of the file
    assert isinstance(from_file(env=env).providers["p"].ingest, IngestClient)


def test_the_shipped_host_file_builds_a_write_path_for_the_bank_script_and_a_read_only_one_for_the_gate(pki, tmp_path, monkeypatch):
    _, live = pki
    root = tmp_path / "root"
    for rel, val in ((".secrets/knowledge/ground_token", "r"), (".secrets/knowledge/ground_write_token", "w")):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(val)
        (root / rel).chmod(0o600)
    monkeypatch.setattr("synapse.knowledge.ground.router.REPO_ROOT", root)
    host = Path(__file__).resolve().parents[1] / "deploy" / "grounding.host.toml"
    env = {"TLS_CLIENT_DIR": str(live / "knowledge-client")}
    assert from_file(host, env, ingest=False).providers["citetrail"].ingest is None   # the gate: no write certificate needed
    with pytest.raises(ConfigError, match="providers.citetrail.*write_tls_dir has no"):
        from_file(host, env)   # the bank script: refused, naming the entry, until scripts/pki.py renew has made the certificate
    shutil.copytree(live / "knowledge-ingest-client", root / ".pki/live/knowledge-ingest-client")
    assert isinstance(from_file(host, env).providers["citetrail"].ingest, IngestClient)


@pytest.fixture
def provider(pki, tmp_path):
    """An mTLS server on an ephemeral port that answers 200 and records the URI SAN of the client certificate it was given."""
    ca, live = pki
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            san = [v for k, v in self.connection.getpeercert()["subjectAltName"] if k == "URI"]
            seen.append((self.path, san))
            body = json.dumps({"documents": [], "next": None} if self.path.startswith("/v1/documents") else {}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*_files(ca.issue(IDENTITIES["ground-provider"], "server", NOW), tmp_path, "srv"))
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=ca.bundle_pem(NOW).decode())
    httpd = HTTPServer(("127.0.0.1", 0), H)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd.server_address[1], seen
    httpd.shutdown()
    httpd.server_close()


def test_a_write_presents_the_ingest_certificate_and_a_read_the_read_certificate(pki, provider, tmp_path):
    _, live = pki
    port, seen = provider
    router = from_file(env=grounding(tmp_path, live, port=port))
    p = router.providers["p"]
    assert p.ingest.list_documents() == []   # the write path: GET /v1/documents is the ingest client's
    asyncio.run(p.client.capabilities(5.0))   # the read path
    asyncio.run(p.client.aclose())
    p.ingest.close()
    assert [(path.split("?")[0], san) for path, san in seen] == [("/v1/documents", [WRITE_SAN]), (seen[1][0], [READ_SAN])]
    assert READ_SAN != WRITE_SAN
