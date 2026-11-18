"""The local certificate authority: a name-constrained root that issues short-lived leaves. Host tooling only (needs `cryptography`)."""
import ipaddress
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from synapse.pki.spec import BACKDATE, CA_LIFETIME, IDENTITIES, LEAF_LIFETIME, TRUST_DOMAIN, IdentitySpec, spiffe_id
from synapse.pki.store import atomic_write, make_private_dir

Role = Literal["server", "client"]


@dataclass(frozen=True)
class Issued:
    cert_pem: bytes
    key_pem: bytes
    ca_pem: bytes  # every CA a peer should trust while a rollover is under way
    not_after: datetime


class Issuer(Protocol):
    """The one place that issues. A cluster swaps LocalCA for cert-manager and nothing else changes."""

    def issue(self, spec: IdentitySpec, role: Role, now: datetime) -> Issued: ...


class CAExistsError(Exception):
    pass


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _serial() -> int:
    return secrets.randbits(128) | (1 << 127)  # 128 bits, never zero


def permitted_subtrees() -> list[x509.GeneralName]:
    """Exactly the names the identities need, derived from the spec: their DNS names, their IPs (as /32 or /128) and the SPIFFE trust domain."""
    out: list[x509.GeneralName] = [x509.DNSName(d) for d in sorted({d for s in IDENTITIES.values() for d in s.dns})]
    out += [x509.IPAddress(ipaddress.ip_network(a)) for a in sorted({a for s in IDENTITIES.values() for a in s.ip})]
    out.append(x509.UniformResourceIdentifier(TRUST_DOMAIN))  # host-form URI constraint: covers spiffe://<TRUST_DOMAIN>/...
    return out


def _new_ca(now: datetime) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Synapse local CA {ski.digest.hex()[:8]}")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(_serial())
            .not_valid_before(now - BACKDATE).not_valid_after(now + CA_LIFETIME)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.NameConstraints(permitted_subtrees=permitted_subtrees(), excluded_subtrees=None), critical=True)
            .add_extension(ski, critical=False)
            .sign(key, hashes.SHA256()))
    return cert, key


def _pem(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


def _read_ca(ca_dir: Path, stem: str) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    cert = x509.load_pem_x509_certificate((ca_dir / f"{stem}.crt").read_bytes())
    key = serialization.load_pem_private_key((ca_dir / f"{stem}.key").read_bytes(), None)
    if key.public_key().public_numbers() != cert.public_key().public_numbers():
        raise ValueError(f"CA certificate and key in {ca_dir} do not match ({stem})")
    return cert, key


class LocalCA:
    def __init__(self, ca_dir: Path, cert: x509.Certificate, key: ec.EllipticCurvePrivateKey) -> None:
        self.ca_dir, self.cert, self._key = ca_dir, cert, key

    @classmethod
    def create(cls, ca_dir: Path, now: datetime) -> "LocalCA":
        if (ca_dir / "ca.key").exists():
            raise CAExistsError(f"a CA already exists at {ca_dir}")
        make_private_dir(ca_dir)
        cert, key = _new_ca(now)
        atomic_write(ca_dir / "ca.key", _key_pem(key))
        atomic_write(ca_dir / "ca.crt", _pem(cert))
        return cls(ca_dir, cert, key)

    @classmethod
    def load(cls, ca_dir: Path) -> "LocalCA":
        return cls(ca_dir, *_read_ca(ca_dir, "ca"))

    @property
    def not_after(self) -> datetime:
        return self.cert.not_valid_after_utc

    @property
    def key_id(self) -> bytes:
        return self.cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest

    @property
    def has_next(self) -> bool:
        return (self.ca_dir / "next.key").exists()

    def prepare_next(self, now: datetime) -> None:
        """Phase 1 of a rollover: a second CA that every bundle will trust. Nothing is issued by it yet."""
        cert, key = _new_ca(now)
        atomic_write(self.ca_dir / "next.key", _key_pem(key))
        atomic_write(self.ca_dir / "next.crt", _pem(cert))

    def switch_issuer(self, now: datetime) -> "LocalCA":
        """Phase 2: the next CA becomes the issuer; the old certificate stays in the bundle until it expires."""
        if not self.has_next:
            raise ValueError("no next CA to switch to; run renew first")
        nxt = _read_ca(self.ca_dir, "next")
        atomic_write(self.ca_dir / "previous.crt", _pem(self.cert))
        atomic_write(self.ca_dir / "ca.key", _key_pem(nxt[1]))
        atomic_write(self.ca_dir / "ca.crt", _pem(nxt[0]))
        (self.ca_dir / "next.key").unlink()
        (self.ca_dir / "next.crt").unlink()
        return LocalCA(self.ca_dir, *nxt)

    def bundle_pem(self, now: datetime) -> bytes:
        """Current CA, then the next one if a rollover is under way, then the previous one while it is unexpired."""
        out = [_pem(self.cert)]
        if (self.ca_dir / "next.crt").exists():
            out.append((self.ca_dir / "next.crt").read_bytes())
        if (self.ca_dir / "previous.crt").exists():
            prev = x509.load_pem_x509_certificate((self.ca_dir / "previous.crt").read_bytes())
            if prev.not_valid_after_utc > now:
                out.append(_pem(prev))
        return b"".join(out)

    def issue(self, spec: IdentitySpec, role: Role, now: datetime) -> Issued:
        if IDENTITIES.get(spec.name) != spec:
            raise ValueError(f"unknown identity {spec.name!r}")
        if role not in ("server", "client") or not getattr(spec, role):
            raise ValueError(f"identity {spec.name!r} may not hold a {role} certificate")
        self._require_permitted(spec)
        return self._sign(spec, role, now)

    def _require_permitted(self, spec: IdentitySpec) -> None:
        """Check against this CA certificate's own NameConstraints: refuse before signing what a verifier would reject."""
        try:
            nc = self.cert.extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees or []
        except x509.ExtensionNotFound:
            raise ValueError("this CA certificate has no name constraints; rotate with new-ca") from None
        dns = [n.value for n in nc if isinstance(n, x509.DNSName)]
        nets = [n.value for n in nc if isinstance(n, x509.IPAddress)]
        hosts = [n.value for n in nc if isinstance(n, x509.UniformResourceIdentifier)]
        for d in spec.dns:
            if "*" in d or not any(d == p or d.endswith("." + p) for p in dns):
                raise ValueError(f"{d!r} is outside the CA's name constraints; refusing to issue for {spec.name!r}")
        for a in spec.ip:
            if not any(ipaddress.ip_address(a) in n for n in nets):
                raise ValueError(f"{a!r} is outside the CA's name constraints; refusing to issue for {spec.name!r}")
        host = urlsplit(spiffe_id(spec.name)).hostname or ""
        if hosts and not any(host == h or host.endswith("." + h) for h in hosts):  # no URI subtree = URIs unconstrained (RFC 5280): an older CA
            raise ValueError(f"URI host {host!r} is outside the CA's name constraints; refusing to issue for {spec.name!r}")

    def _sign(self, spec: IdentitySpec, role: Role, now: datetime) -> Issued:
        if now >= self.not_after:
            raise ValueError("the CA has expired; run renew --switch-issuer or recreate it")
        key = ec.generate_private_key(ec.SECP256R1())
        names: list[x509.GeneralName] = [x509.DNSName(d) for d in spec.dns]
        names += [x509.IPAddress(ipaddress.ip_address(a)) for a in spec.ip]
        names.append(x509.UniformResourceIdentifier(spiffe_id(spec.name)))
        eku = ExtendedKeyUsageOID.SERVER_AUTH if role == "server" else ExtendedKeyUsageOID.CLIENT_AUTH
        not_after = min(now + LEAF_LIFETIME, self.not_after)
        # empty subject + critical SAN: OpenSSL never falls back to a CN, so the CA's DNS constraints cover every name
        cert = (x509.CertificateBuilder().subject_name(x509.Name([])).issuer_name(self.cert.subject).public_key(key.public_key())
                .serial_number(_serial()).not_valid_before(now - BACKDATE).not_valid_after(not_after)
                .add_extension(x509.SubjectAlternativeName(names), critical=True)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([eku]), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key()), critical=False)
                .sign(self._key, hashes.SHA256()))
        return Issued(_pem(cert), _key_pem(key), self.bundle_pem(now), not_after)
