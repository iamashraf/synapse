"""Helpers for the TLS tests: in-memory handshakes and ready-made PKI folders. No network is used here."""
import asyncio
import ssl
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from synapse.pki.local_ca import Issued, LocalCA
from synapse.pki.spec import IDENTITIES, IdentitySpec
from synapse.pki.store import write_identity
from synapse.tls.asgi import serve_async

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


def issue_client_with_uris(ca: LocalCA, uris: list[str], now: datetime = NOW) -> Issued:
    """Signs a CA-valid client leaf whose URI SANs are exactly `uris` (none, or several), skipping the engine's one-URI rule."""
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from synapse.pki.local_ca import BACKDATE, LEAF_LIFETIME, _key_pem, _pem, _serial
    key = ec.generate_private_key(ec.SECP256R1())
    names = [x509.UniformResourceIdentifier(u) for u in uris] or [x509.IPAddress(ipaddress.ip_address("127.0.0.2"))]  # a SAN extension may not be empty
    cert = (x509.CertificateBuilder().subject_name(x509.Name([])).issuer_name(ca.cert.subject).public_key(key.public_key())
            .serial_number(_serial()).not_valid_before(now - BACKDATE).not_valid_after(now + LEAF_LIFETIME)
            .add_extension(x509.SubjectAlternativeName(names), critical=True)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(ca._key, hashes.SHA256()))
    return Issued(_pem(cert), _key_pem(key), ca.bundle_pem(now), now + LEAF_LIFETIME)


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


class LiveServer:
    """synapse.tls.asgi.serve_async on 127.0.0.1 ports chosen by the OS, in a thread. Use as a context manager."""

    def __init__(self, app, listeners, policy, *, complete: bool = True) -> None:
        self.app, self.listeners, self.policy, self.complete = app, listeners, policy, complete
        self.ports: dict[str, int] = {}
        self._ready = threading.Event()
        self._error: BaseException | None = None

    def __enter__(self) -> "LiveServer":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        assert self._ready.wait(10), "server did not start in time"
        if self._error is not None:
            raise self._error
        return self

    def _run(self) -> None:
        async def main() -> None:
            self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
            await serve_async(self.app, self.listeners, self.policy, complete=self.complete, stop=self._stop,
                              on_ready=lambda ports: (self.ports.update(ports), self._ready.set()))
        try:
            asyncio.run(main())
        except BaseException as e:  # raised again by __enter__ if startup failed
            self._error = e
            self._ready.set()

    def __exit__(self, *exc) -> None:
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)


def raw_ctx(live: Path, folder: str | None) -> ssl.SSLContext:
    """A client context that does not go through client_context(), so it can present an expired or foreign certificate."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(live / "agent-client" / "ca.crt"))
    if folder:
        ctx.load_cert_chain(live / folder / "tls.crt", live / folder / "tls.key")
    return ctx
