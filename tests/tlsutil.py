"""Helpers for the TLS tests: in-memory handshakes and ready-made PKI folders. No network is used here."""
import ssl
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from synapse.pki.local_ca import Issued, LocalCA
from synapse.pki.spec import IDENTITIES, IdentitySpec
from synapse.pki.store import write_identity

# Real time, taken once: stdlib ssl checks validity against the system clock and cannot be told otherwise.
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _files(issued: Issued, tmp: Path, stem: str) -> tuple[str, str]:
    crt, key = tmp / f"{stem}.crt", tmp / f"{stem}.key"
    crt.write_bytes(issued.cert_pem)
    key.write_bytes(issued.key_pem)
    key.chmod(0o600)
    return str(crt), str(key)


def _pump(client: ssl.SSLObject, server: ssl.SSLObject, cout: ssl.MemoryBIO, sout: ssl.MemoryBIO, cin: ssl.MemoryBIO, sin: ssl.MemoryBIO) -> None:
    done = {"c": False, "s": False}
    for _ in range(50):
        for name, obj in (("c", client), ("s", server)):
            if not done[name]:
                try:
                    obj.do_handshake()
                    done[name] = True
                except ssl.SSLWantReadError:
                    pass
        if data := cout.read():
            sin.write(data)
        if data := sout.read():
            cin.write(data)
        if all(done.values()):
            return
    raise TimeoutError("handshake did not finish")


def handshake(server: Issued, client: Issued | None, *, trust_pem: bytes, client_trust_pem: bytes | None = None, host: str) -> dict:
    """A TLS handshake in memory. Returns the server's view of the client certificate. Raises ssl.SSLError on refusal."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(*_files(server, tmp, "server"))
        sctx.verify_mode = ssl.CERT_REQUIRED if client else ssl.CERT_NONE
        sctx.load_verify_locations(cadata=(client_trust_pem or trust_pem).decode())
        cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        cctx.load_verify_locations(cadata=trust_pem.decode())
        if client:
            cctx.load_cert_chain(*_files(client, tmp, "client"))
    cin, cout, sin, sout = (ssl.MemoryBIO() for _ in range(4))
    c = cctx.wrap_bio(cin, cout, server_hostname=host)
    s = sctx.wrap_bio(sin, sout, server_side=True)
    _pump(c, s, cout, sout, cin, sin)
    return s.getpeercert() or {}


def verify_with_stdlib(server: Issued, trust_pem: bytes, host: str) -> None:
    """Raises ssl.SSLCertVerificationError if a client trusting trust_pem refuses this server certificate for host."""
    handshake(server, None, trust_pem=trust_pem, host=host)


def tls_handshake(ca: LocalCA, *, server: str, client: str, now: datetime, host: str) -> dict:
    bundle = ca.bundle_pem(now)
    return handshake(ca.issue(IDENTITIES[server], "server", now), ca.issue(IDENTITIES[client], "client", now), trust_pem=bundle, host=host)


def issue_unchecked(ca: LocalCA, *, dns: str, now: datetime = NOW) -> Issued:
    """Signs a server leaf with the CA key, skipping the check that the name belongs to a Synapse identity."""
    return ca._sign(IdentitySpec("rogue", dns=(dns,), server=True), "server", now)


def make_pki(tmp_path: Path, now: datetime) -> LocalCA:
    """A CA plus every identity folder under tmp_path/live; also a client folder from a second CA and an expired one."""
    ca = LocalCA.create(tmp_path / "ca", now)
    live = tmp_path / "live"
    for spec in IDENTITIES.values():
        for role in ("server", "client"):
            if getattr(spec, role):
                write_identity(live, f"{spec.name}-{role}", ca.issue(spec, role, now))
    other = LocalCA.create(tmp_path / "other-ca", now)
    write_identity(live, "agent-otherca-client", other.issue(IDENTITIES["agent"], "client", now))
    write_identity(live, "agent-expired-client", ca.issue(IDENTITIES["agent"], "client", now - timedelta(days=2)))
    return ca
