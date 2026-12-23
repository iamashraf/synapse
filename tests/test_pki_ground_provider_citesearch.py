"""citesearch's own server identity: the names of ground-provider, its own key and SPIFFE URI. Names the CA already permits, so no CA roll."""
import importlib.util
import shutil
import stat
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from tlsutil import NOW

from synapse.pki import local_ca
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES, LEAF_LIFETIME, spiffe_id

NAME = "ground-provider-citesearch"
FOLDER = NAME + "-server"


def load_cli():
    spec = importlib.util.spec_from_file_location("pki_cli", Path(__file__).resolve().parents[1] / "scripts" / "pki.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    return cli


def test_it_is_last_server_only_and_holds_exactly_the_names_ground_provider_holds():
    i, g = IDENTITIES[NAME], IDENTITIES["ground-provider"]
    assert list(IDENTITIES)[-1] == NAME and i.server and not i.client and not i.public_trust
    assert (i.dns, i.ip) == (g.dns, g.ip) == (("host.containers.internal",), ("127.0.0.1",))
    assert spiffe_id(NAME) == "spiffe://synapse.internal/ground-provider-citesearch" != spiffe_id("ground-provider")


def test_a_ca_made_before_it_signs_it_with_server_auth_only_and_its_own_uri(tmp_path, monkeypatch):
    """The answer to "does it need a CA roll?": no. The CA's name constraints are DNS and IP only, and both are already permitted."""
    monkeypatch.setattr(local_ca, "IDENTITIES", {n: s for n, s in IDENTITIES.items() if n != NAME})
    old = LocalCA.create(tmp_path / "old", NOW)
    monkeypatch.undo()
    c = x509.load_pem_x509_certificate(old.issue(IDENTITIES[NAME], "server", NOW).cert_pem)
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["host.containers.internal"]
    assert [str(a) for a in san.get_values_for_type(x509.IPAddress)] == ["127.0.0.1"]
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == [spiffe_id(NAME)]
    assert list(c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.SERVER_AUTH]
    assert c.not_valid_after_utc - NOW <= LEAF_LIFETIME
    with pytest.raises(ValueError, match="may not hold a client"):
        old.issue(IDENTITIES[NAME], "client", NOW)


def test_renew_issues_it_owner_only_beside_ground_provider_with_a_different_key(tmp_path):
    cli = load_cli()
    cli.init(tmp_path, NOW, False)
    cli.renew(tmp_path, NOW)
    live = tmp_path / "live"
    shutil.rmtree(live / FOLDER)
    other = (live / "ground-provider-server" / "tls.crt").read_bytes()
    cli.renew(tmp_path, NOW)
    assert {p.name for p in (live / FOLDER).iterdir()} == {"tls.crt", "tls.key", "ca.crt"}
    assert stat.S_IMODE((live / FOLDER / "tls.key").stat().st_mode) == 0o600 and stat.S_IMODE((live / FOLDER).stat().st_mode) == 0o700
    assert (live / "ground-provider-server" / "tls.crt").read_bytes() == other   # the sibling is untouched
    assert (live / FOLDER / "tls.key").read_bytes() != (live / "ground-provider-server" / "tls.key").read_bytes()


def test_check_reports_it_missing_and_the_renewer_renews_it_inside_the_window(tmp_path, capsys):
    cli = load_cli()
    cli.init(tmp_path, NOW, False)
    cli.renew(tmp_path, NOW)
    assert cli.check(tmp_path, NOW, 1) == 0
    shutil.rmtree(tmp_path / "live" / FOLDER)
    capsys.readouterr()
    assert cli.check(tmp_path, NOW, 1) == 1 and f"{FOLDER} missing" in capsys.readouterr().out
    cli.renew(tmp_path, NOW)
    first = (tmp_path / "live" / FOLDER / "tls.crt").read_bytes()
    cli.watch(tmp_path, 3600, now_fn=lambda: NOW + LEAF_LIFETIME - timedelta(hours=1), sleep_fn=lambda s: None, iterations=1)
    assert (tmp_path / "live" / FOLDER / "tls.crt").read_bytes() != first
