"""The ingest write identity: its own client certificate, so a provider can allow writes from it and reads from the read identity, never both."""
import importlib.util
import stat
from pathlib import Path

from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from tlsutil import NOW

from synapse.pki import local_ca
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES, LEAF_LIFETIME, spiffe_id

FOLDER = "knowledge-ingest-client"


def test_the_ingest_identity_is_last_client_only_with_no_names_beyond_its_spiffe_id():
    i = IDENTITIES["knowledge-ingest"]
    assert list(IDENTITIES)[-2] == "knowledge-ingest" and i.client and not i.server
    assert i.dns == () and i.ip == () and not i.public_trust
    assert spiffe_id("knowledge-ingest") == "spiffe://synapse.internal/knowledge-ingest" != spiffe_id("knowledge")


def test_a_ca_made_before_it_signs_a_client_only_certificate_with_its_own_spiffe_id(tmp_path, monkeypatch):
    monkeypatch.setattr(local_ca, "IDENTITIES", {n: s for n, s in IDENTITIES.items() if n != "knowledge-ingest"})
    old = LocalCA.create(tmp_path / "old", NOW)
    monkeypatch.undo()
    issued = old.issue(IDENTITIES["knowledge-ingest"], "client", NOW)
    c = x509.load_pem_x509_certificate(issued.cert_pem)
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == ["spiffe://synapse.internal/knowledge-ingest"]
    assert not san.get_values_for_type(x509.DNSName) and not san.get_values_for_type(x509.IPAddress)
    assert list(c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.CLIENT_AUTH]
    assert c.not_valid_after_utc - c.not_valid_before_utc <= LEAF_LIFETIME + local_ca.BACKDATE * 2   # the same lifetime rule as every leaf


def test_renew_writes_its_folder_with_a_private_key_and_leaves_the_others_alone(tmp_path):
    """What scripts/pki.py renew and watch do: the folder is issued, tls.key is owner-only, the read identity's folder is untouched."""
    spec = importlib.util.spec_from_file_location("pki_cli", Path(__file__).resolve().parents[1] / "scripts" / "pki.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cli.init(tmp_path, NOW, False)
    cli.renew(tmp_path, NOW)
    folder = tmp_path / "live" / FOLDER
    assert {p.name for p in folder.iterdir()} == {"tls.crt", "tls.key", "ca.crt"}
    assert stat.S_IMODE((folder / "tls.key").stat().st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700
    read = (tmp_path / "live" / "knowledge-client" / "tls.crt").read_bytes()
    assert (folder / "tls.crt").read_bytes() != read
    import shutil
    shutil.rmtree(folder)
    cli.renew(tmp_path, NOW)   # a missing folder is issued again, the read folder stays as it was
    assert (folder / "tls.crt").exists() and (tmp_path / "live" / "knowledge-client" / "tls.crt").read_bytes() == read
