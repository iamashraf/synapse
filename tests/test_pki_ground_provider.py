"""The grounding provider's own server identity: names the CA already permits, so no CA roll."""
from cryptography import x509
from tlsutil import NOW

from synapse.pki import local_ca
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES, spiffe_id


def test_ground_provider_is_last_server_only_and_uses_only_names_the_stt_identity_already_has():
    g = IDENTITIES["ground-provider"]
    assert list(IDENTITIES)[-3] == "ground-provider" and g.server and not g.client
    assert g.dns == ("host.containers.internal",) and g.ip == ("127.0.0.1",)
    assert set(g.dns) <= set(IDENTITIES["stt"].dns) and set(g.ip) <= set(IDENTITIES["stt"].ip)


def test_a_ca_made_before_it_signs_it_with_its_own_spiffe_id(tmp_path, monkeypatch):
    monkeypatch.setattr(local_ca, "IDENTITIES", {n: s for n, s in IDENTITIES.items() if n != "ground-provider"})
    old = LocalCA.create(tmp_path / "old", NOW)
    monkeypatch.undo()
    c = x509.load_pem_x509_certificate(old.issue(IDENTITIES["ground-provider"], "server", NOW).cert_pem)
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["host.containers.internal"]
    assert [str(a) for a in san.get_values_for_type(x509.IPAddress)] == ["127.0.0.1"]
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == [spiffe_id("ground-provider")]


def test_renew_issues_the_missing_identity_into_its_folder(tmp_path):
    """The command the owner runs: scripts/pki.py renew writes .pki/live/ground-provider-server and leaves the other folders alone."""
    import importlib.util
    import shutil
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("pki_cli", Path(__file__).resolve().parents[1] / "scripts" / "pki.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cli.init(tmp_path, NOW, False)
    cli.renew(tmp_path, NOW)
    folder = tmp_path / "live" / "ground-provider-server"
    shutil.rmtree(folder)
    other = (tmp_path / "live" / "stt-server" / "tls.crt").read_bytes()
    cli.renew(tmp_path, NOW)
    assert {p.name for p in folder.iterdir()} == {"tls.crt", "tls.key", "ca.crt"}
    assert (tmp_path / "live" / "stt-server" / "tls.crt").read_bytes() == other
