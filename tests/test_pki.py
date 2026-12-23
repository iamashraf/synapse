import ipaddress
import ssl
import stat
import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

from scripts import pki
from scripts.pki import main as pki_main
from synapse.pki.local_ca import CAExistsError, LocalCA
from synapse.pki.spec import BACKDATE, IDENTITIES, LEAF_LIFETIME, IdentitySpec, spiffe_id
from synapse.pki.store import expiry, needs_renewal, write_identity
from tests.tlsutil import NOW, issue_unchecked, tls_handshake, verify_with_stdlib

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = [f"{s.name}-{r}" for s in IDENTITIES.values() for r in ("server", "client") if getattr(s, r)]


@pytest.fixture
def ca(tmp_path):
    return LocalCA.create(tmp_path / "ca", NOW)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_PKI_DIR", str(tmp_path / ".pki"))
    return tmp_path / ".pki"


def certs(pem: bytes) -> list[x509.Certificate]:
    return x509.load_pem_x509_certificates(pem)


def leaf(root: Path, folder: str) -> x509.Certificate:
    return certs((root / "live" / folder / "tls.crt").read_bytes())[0]


def ski(cert: x509.Certificate) -> bytes:
    return cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest


def aki(cert: x509.Certificate) -> bytes:
    return cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier


def test_identities_match_the_plan_table():
    assert list(IDENTITIES) == ["callstate", "memory", "knowledge", "tts", "stt", "agent", "livekit", "langfuse", "langfuse-redis",
                                "langfuse-postgres", "langfuse-clickhouse", "langfuse-minio", "ops", "retention", "console", "owner-cli", "studio", "studio-runner", "studio-assistant",
                                "control", "egress", "optimiser", "e2e", "staff-gateway", "observer", "callstate-postgres", "mcp", "grafana", "otel-collector", "recovery", "recovery-agent", "ground-provider", "knowledge-ingest", "ground-provider-citesearch"]
    assert [n for n, s in IDENTITIES.items() if s.public_trust] == ["agent"]
    assert spiffe_id("agent") == "spiffe://synapse.internal/agent"
    assert not IDENTITIES["agent"].server and not IDENTITIES["stt"].client and not IDENTITIES["ops"].server


def test_grafana_and_the_collector_come_before_the_recovery_identities():
    assert list(IDENTITIES)[-7:-5] == ["grafana", "otel-collector"]
    assert IDENTITIES["grafana"].server and not IDENTITIES["grafana"].client and IDENTITIES["grafana"].dns == ()
    c = IDENTITIES["otel-collector"]  # its client certificate toward langfuse-tls, for the Builder spans it forwards
    assert c.client and not c.server and c.dns == () and c.ip == ()


@pytest.mark.parametrize("name,role", [("grafana", "server"), ("otel-collector", "client")])
def test_a_late_identity_issues_under_a_ca_made_before_it(tmp_path, monkeypatch, name, role):
    """No new CA subtree: grafana's 127.0.0.1 is already permitted and the collector has no DNS or IP name, so a live CA made
    before either still signs it (no CA rotation)."""
    from synapse.pki import local_ca
    before = {n: s for n, s in IDENTITIES.items() if n not in ("grafana", "otel-collector")}
    monkeypatch.setattr(local_ca, "IDENTITIES", before)
    old_ca = LocalCA.create(tmp_path / "old", NOW)
    monkeypatch.undo()
    c = x509.load_pem_x509_certificate(old_ca.issue(IDENTITIES[name], role, NOW).cert_pem)
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert [str(a) for a in san.get_values_for_type(x509.IPAddress)] == (["127.0.0.1"] if name == "grafana" else [])
    assert san.get_values_for_type(x509.DNSName) == []
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == [spiffe_id(name)]


def test_create_refuses_existing_ca(tmp_path):
    LocalCA.create(tmp_path / "ca", NOW)
    with pytest.raises(CAExistsError):
        LocalCA.create(tmp_path / "ca", NOW)


def test_ca_is_constrained(ca):
    c = x509.load_pem_x509_certificate(ca.bundle_pem(NOW))
    bc = c.extensions.get_extension_for_class(x509.BasicConstraints)
    assert bc.critical and bc.value.ca and bc.value.path_length == 0
    ku = c.extensions.get_extension_for_class(x509.KeyUsage)
    assert ku.critical and ku.value.key_cert_sign and ku.value.crl_sign
    nc = c.extensions.get_extension_for_class(x509.NameConstraints)
    assert nc.critical and x509.DNSName("callstate") in nc.value.permitted_subtrees
    assert x509.IPAddress(ipaddress.ip_network("127.0.0.1/32")) in nc.value.permitted_subtrees
    assert x509.DNSName("api.anthropic.com") not in nc.value.permitted_subtrees


RESERVED = ["callstate", "call.localhost", "livekit", "egress", "host.containers.internal", "console", "console.localhost", "traces.localhost", "studio"]


def test_reserved_names_are_permitted_and_others_are_not(ca):
    nc = x509.load_pem_x509_certificate(ca.bundle_pem(NOW)).extensions.get_extension_for_class(x509.NameConstraints).value
    for n in RESERVED:
        assert x509.DNSName(n) in nc.permitted_subtrees
    assert x509.DNSName("evil.example") not in nc.permitted_subtrees


def test_new_identities_issue_and_clients_carry_spiffe(ca):
    for name, role in (("retention", "client"), ("stt", "server"), ("console", "server"), ("console", "client"), ("studio", "server"), ("studio", "client"), ("owner-cli", "client"), ("studio-runner", "client"), ("studio-assistant", "client")):
        c = x509.load_pem_x509_certificate(ca.issue(IDENTITIES[name], role, NOW).cert_pem)
        san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if role == "client":
            assert san.get_values_for_type(x509.UniformResourceIdentifier) == [f"spiffe://synapse.internal/{name}"]
    assert IDENTITIES["retention"].dns == () and not IDENTITIES["retention"].server
    assert IDENTITIES["console"].dns == ("console", "console.localhost", "traces.localhost") and IDENTITIES["studio"].dns == ("studio",)
    assert all(not IDENTITIES[n].server and IDENTITIES[n].dns == () for n in ("owner-cli", "studio-runner", "studio-assistant"))
    assert IDENTITIES["stt"].dns == ("egress", "host.containers.internal")


def test_spec_identities_control_egress_optimiser_e2e_are_reserved():
    c = IDENTITIES["control"]
    assert (c.dns, c.server, c.client) == (("control",), True, True)
    for name in ("egress", "optimiser", "e2e"):
        s = IDENTITIES[name]
        assert (s.dns, s.server, s.client) == ((), False, True), name
    assert "staff.localhost" not in {d for s in IDENTITIES.values() for d in s.dns}
    assert spiffe_id("control") == "spiffe://synapse.internal/control"


def test_host_cli_folders_cover_the_new_identities():
    names = {f for f, _, _ in pki.folders()}
    assert {"retention-client", "console-server", "console-client"} <= names and "retention-server" not in names


def test_server_leaf_names_eku_and_lifetime(ca):
    i = ca.issue(IDENTITIES["callstate"], "server", NOW)
    c = x509.load_pem_x509_certificate(i.cert_pem)
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["callstate", "call.localhost"]
    assert san.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address("127.0.0.1")]
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == ["spiffe://synapse.internal/callstate"]
    assert list(c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.SERVER_AUTH]
    assert c.not_valid_before_utc == NOW - BACKDATE and c.not_valid_after_utc == NOW + LEAF_LIFETIME
    assert i.not_after == c.not_valid_after_utc


def test_client_leaf_is_client_only(ca):
    c = x509.load_pem_x509_certificate(ca.issue(IDENTITIES["agent"], "client", NOW).cert_pem)
    assert list(c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.CLIENT_AUTH]


def test_unknown_identity_or_role_refused(ca):
    with pytest.raises(ValueError):
        ca.issue(IdentitySpec("evil", dns=("api.anthropic.com",), server=True), "server", NOW)
    with pytest.raises(ValueError):
        ca.issue(IDENTITIES["agent"], "server", NOW)
    with pytest.raises(ValueError):
        ca.issue(IdentitySpec("memory", dns=("memory", "api.anthropic.com"), server=True, client=True), "server", NOW)


def test_chain_verifies_with_stdlib_ssl(ca):
    peer = tls_handshake(ca, server="callstate", client="agent", now=NOW, host="callstate")
    assert ("URI", "spiffe://synapse.internal/agent") in peer["subjectAltName"]


def test_constraints_block_public_names(ca):
    rogue = issue_unchecked(ca, dns="api.anthropic.com")
    with pytest.raises(ssl.SSLCertVerificationError):
        verify_with_stdlib(rogue, ca.bundle_pem(NOW), host="api.anthropic.com")
    ok = issue_unchecked(ca, dns="callstate")
    verify_with_stdlib(ok, ca.bundle_pem(NOW), host="callstate")


def test_files_and_folders_owner_only(ca, tmp_path):
    write_identity(tmp_path / "live", "agent-client", ca.issue(IDENTITIES["agent"], "client", NOW))
    d = tmp_path / "live" / "agent-client"
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert all(stat.S_IMODE((d / f).stat().st_mode) == 0o600 for f in ("tls.key", "tls.crt", "ca.crt"))
    assert sorted(p.name for p in d.iterdir()) == ["ca.crt", "tls.crt", "tls.key"]


def test_trust_extra_writes_trust_pem(ca, tmp_path):
    i = ca.issue(IDENTITIES["agent"], "client", NOW)
    write_identity(tmp_path / "live", "agent-client", i, trust_extra=b"EXTRA\n")
    assert (tmp_path / "live" / "agent-client" / "trust.pem").read_bytes() == b"EXTRA\n" + i.ca_pem


def test_expiry_and_needs_renewal_thresholds(ca, tmp_path):
    live = tmp_path / "live"
    i = ca.issue(IDENTITIES["agent"], "client", NOW)
    write_identity(live, "agent-client", i)
    assert expiry(live) == {"agent-client": NOW + LEAF_LIFETIME}
    assert needs_renewal(live, "missing-client", NOW)
    assert not needs_renewal(live, "agent-client", NOW + timedelta(hours=16))
    assert needs_renewal(live, "agent-client", NOW + timedelta(hours=16, seconds=1))


def test_renew_only_when_due(root):
    assert pki_main(["init"], now=NOW) == 0
    assert pki_main(["renew"], now=NOW) == 0
    assert sorted(p.name for p in (root / "live").iterdir()) == sorted(FOLDERS)
    files = sorted((root / "live").glob("*/*"))
    before = {p: p.stat().st_mtime_ns for p in files}
    assert pki_main(["renew"], now=NOW + timedelta(hours=16)) == 0
    assert {p: p.stat().st_mtime_ns for p in files} == before
    assert pki_main(["renew"], now=NOW + timedelta(hours=16, seconds=1)) == 0
    after = {p: p.stat().st_mtime_ns for p in files}
    for folder in FOLDERS:
        assert after[root / "live" / folder / "tls.crt"] != before[root / "live" / folder / "tls.crt"], folder
    assert (root / "live" / "agent-client" / "trust.pem").stat().st_size > (root / "live" / "agent-client" / "ca.crt").stat().st_size
    assert not (root / "live" / "memory-client" / "trust.pem").exists()


def test_renew_force_reissues_everything(root):
    pki_main(["init"], now=NOW)
    pki_main(["renew"], now=NOW)
    old = {f: leaf(root, f).serial_number for f in FOLDERS}
    pki_main(["renew", "--force"], now=NOW + timedelta(minutes=1))
    assert all(leaf(root, f).serial_number != old[f] for f in FOLDERS)


def test_init_twice(root, capsys):
    assert pki_main(["init"], now=NOW) == 0
    key = (root / "ca" / "ca.key").read_bytes()
    assert pki_main(["init", "--if-absent"], now=NOW) == 0
    assert (root / "ca" / "ca.key").read_bytes() == key
    assert pki_main(["init"], now=NOW) == 1
    assert "a CA already exists at" in capsys.readouterr().out


def test_renew_without_ca_fails(root):
    assert pki_main(["renew"], now=NOW) == 1


def test_rollover_is_two_phase(root):
    pki_main(["init"], now=NOW)
    pki_main(["renew"], now=NOW)
    old_ca = LocalCA.load(root / "ca")
    old_leaf = old_ca.issue(IDENTITIES["callstate"], "server", NOW)
    later = NOW + timedelta(days=61)

    assert pki_main(["renew"], now=later) == 0
    assert (root / "ca" / "next.crt").exists()
    old_ski = ski(certs((root / "ca" / "ca.crt").read_bytes())[0])
    for f in FOLDERS:
        assert len(certs((root / "live" / f / "ca.crt").read_bytes())) == 2, f
        assert aki(leaf(root, f)) == old_ski, f
    assert (root / "live" / "agent-client" / "trust.pem").read_bytes().count(b"BEGIN CERTIFICATE") > 2

    assert pki_main(["renew", "--switch-issuer"], now=later) == 0
    new_ski = ski(certs((root / "ca" / "ca.crt").read_bytes())[0])
    assert new_ski != old_ski and (root / "ca" / "previous.crt").exists() and not (root / "ca" / "next.crt").exists()
    for f in FOLDERS:
        assert aki(leaf(root, f)) == new_ski, f
    verify_with_stdlib(old_leaf, LocalCA.load(root / "ca").bundle_pem(later), host="callstate")


def test_switch_without_next_ca_fails(root):
    pki_main(["init"], now=NOW)
    assert pki_main(["renew", "--switch-issuer"], now=NOW) == 1


def test_phase_one_alone_never_switches_issuer(root):
    pki_main(["init"], now=NOW)
    pki_main(["renew"], now=NOW + timedelta(days=61))
    pki_main(["renew"], now=NOW + timedelta(days=61))
    assert (root / "ca" / "next.crt").exists() and not (root / "ca" / "previous.crt").exists()


def test_leaf_never_outlives_its_ca(ca):
    ca_after = certs(ca.bundle_pem(NOW))[0].not_valid_after_utc
    late = ca_after - timedelta(hours=2)
    assert ca.issue(IDENTITIES["memory"], "server", late).not_after == ca_after
    with pytest.raises(ValueError):
        ca.issue(IDENTITIES["memory"], "server", ca_after)


def test_leaf_subject_empty_and_san_critical(ca):
    c = x509.load_pem_x509_certificate(ca.issue(IDENTITIES["memory"], "server", NOW).cert_pem)
    assert len(c.subject) == 0
    assert c.extensions.get_extension_for_class(x509.SubjectAlternativeName).critical
    assert not c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert 0 < c.serial_number < 2**128 and c.serial_number.bit_length() > 100


def test_status_and_check(root, capsys):
    assert pki_main(["status"], now=NOW) == 1
    pki_main(["init"], now=NOW)
    pki_main(["renew"], now=NOW)
    capsys.readouterr()
    assert pki_main(["status"], now=NOW) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("ca expires ") and len(lines) == 1 + len(FOLDERS)
    assert f"agent-client expires {(NOW + LEAF_LIFETIME).strftime('%Y-%m-%dT%H:%M:%SZ')} (24h left)" in lines
    assert pki_main(["check"], now=NOW) == 0
    assert pki_main(["check", "--min-hours", "25"], now=NOW) == 1
    assert pki_main(["check"], now=NOW + timedelta(hours=24)) == 1


def test_status_names_a_retired_folder_and_check_ignores_it(root, capsys):
    """A folder no identity issues any more (the per-agent certificates) is never renewed: status says so, check passes."""
    pki_main(["init"], now=NOW)
    pki_main(["renew"], now=NOW)
    __import__("shutil").copytree(root / "live" / "agent-client", root / "live" / "agent-lost-card-client")  # as an old PKI holds it
    capsys.readouterr()
    assert pki_main(["status"], now=NOW + timedelta(hours=30)) == 1  # the live folders lapsed too; the retired one is no problem of its own
    out = capsys.readouterr().out
    assert "agent-lost-card-client retired: no identity issues it, safe to delete" in out
    pki_main(["renew"], now=NOW + timedelta(hours=30))
    assert pki_main(["check"], now=NOW + timedelta(hours=30)) == 0
    assert pki_main(["status"], now=NOW + timedelta(hours=30)) == 0


def test_check_reports_missing_folder_and_pending_phase_two(root, capsys):
    pki_main(["init"], now=NOW)
    pki_main(["renew"], now=NOW)
    (root / "live" / "ops-client" / "tls.crt").unlink()
    capsys.readouterr()
    assert pki_main(["check"], now=NOW) == 1
    assert "ops-client" in capsys.readouterr().out
    pki_main(["renew"], now=NOW + timedelta(days=61))
    assert pki_main(["check"], now=NOW + timedelta(days=61)) == 0
    assert pki_main(["check"], now=NOW + timedelta(days=84)) == 1
    assert "restart" in capsys.readouterr().out


def test_watch_renews_by_wall_clock(root, capsys):
    pki_main(["init"], now=NOW)
    clock = [NOW]
    steps = iter([60, 17 * 3600, 60, 60])

    def sleep(_: float) -> None:
        clock[0] += timedelta(seconds=next(steps))

    pki.watch(root, 3600, now_fn=lambda: clock[0], sleep_fn=sleep, iterations=4)
    out = capsys.readouterr().out.splitlines()
    assert sum(l.startswith("renewed ") for l in out) == 2 * len(FOLDERS)


def test_watch_runs_the_on_renew_program_only_after_a_pass_that_renewed(root, tmp_path):
    pki_main(["init"], now=NOW)
    hook = tmp_path / "hook.sh"
    hook.write_text(f'#!/bin/sh\necho x >> {tmp_path}/ran\n')
    hook.chmod(0o755)
    clock = [NOW]
    steps = iter([60, 17 * 3600, 60, 60])

    def sleep(_: float) -> None:
        clock[0] += timedelta(seconds=next(steps))

    pki.watch(root, 3600, now_fn=lambda: clock[0], sleep_fn=sleep, iterations=4, on_renew=str(hook))
    assert (tmp_path / "ran").read_text().count("x") == 2


def test_watch_hook_does_not_run_on_a_pass_due_by_interval_that_renewed_nothing(root, tmp_path):
    pki_main(["init"], now=NOW)
    hook = tmp_path / "hook.sh"
    hook.write_text(f'#!/bin/sh\necho x >> {tmp_path}/ran\n')
    hook.chmod(0o755)
    clock = [NOW]
    steps = iter([60, 2 * 3600, 60])

    def sleep(_: float) -> None:
        clock[0] += timedelta(seconds=next(steps))

    pki.watch(root, 3600, now_fn=lambda: clock[0], sleep_fn=sleep, iterations=3, on_renew=str(hook))
    assert (tmp_path / "ran").read_text().count("x") == 1


def test_cli_never_prints_keys(root, capsys):
    for args in (["init"], ["renew"], ["status"], ["check"]):
        pki_main(args, now=NOW)
    out = capsys.readouterr()
    assert "PRIVATE KEY" not in out.out + out.err


def test_pki_dir_never_reaches_git_or_images():
    assert subprocess.run(["git", "check-ignore", "-q", ".pki/x"], cwd=ROOT).returncode == 0
    allowed = [l[1:] for l in (ROOT / ".containerignore").read_text().splitlines() if l.startswith("!")]
    assert not any(a.startswith(".pki") for a in allowed)


def test_cryptography_is_used_only_by_the_certificate_engine_and_the_sealed_store():
    users = {str(p.relative_to(ROOT)) for p in (ROOT / "synapse").rglob("*.py")
             if re.search(r"(?m)^\s*(import|from) cryptography", p.read_text())}
    assert users == {"synapse/callstate/seal.py", "synapse/pki/local_ca.py", "synapse/pki/store.py"}


def test_spec_module_does_not_import_cryptography():
    r = subprocess.run([sys.executable, "-S", "-c", "import synapse.pki.spec, sys; assert 'cryptography' not in sys.modules"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_leaf_lifetime_knob_defaults_to_24h_and_is_bounded():
    from synapse.pki.spec import leaf_lifetime
    assert leaf_lifetime(None) == leaf_lifetime("") == timedelta(hours=24) == LEAF_LIFETIME
    assert leaf_lifetime("336") == timedelta(days=14)
    assert leaf_lifetime("9") == timedelta(hours=9) and leaf_lifetime("720") == timedelta(days=30)
    for bad in ("0", "1", "8", "721", "-5", "abc"):
        with pytest.raises(ValueError):
            leaf_lifetime(bad)


def test_leaf_lifetime_env_reaches_issued_leaf(tmp_path):
    code = ("import sys; from datetime import datetime, timezone; from synapse.pki.local_ca import LocalCA; from synapse.pki.spec import IDENTITIES; "
            "from cryptography import x509; now=datetime.now(timezone.utc); ca=LocalCA.create(__import__('pathlib').Path(sys.argv[1]), now); "
            "c=x509.load_pem_x509_certificate(ca.issue(IDENTITIES['tts'],'client',now).cert_pem); print(round((c.not_valid_after_utc-now).total_seconds()/3600))")
    import os
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path / "ca")], capture_output=True, text=True, cwd=ROOT,
                         env={**os.environ, "SYNAPSE_PKI_LEAF_HOURS": "336"}, timeout=60)
    assert out.stdout.strip() == "336", out.stderr


def _openssl_verify(tmp_path, ca, issued):
    (tmp_path / "ca.pem").write_bytes(ca.bundle_pem(NOW))
    (tmp_path / "leaf.pem").write_bytes(issued.cert_pem)
    r = subprocess.run(["openssl", "verify", "-no_check_time", "-CAfile", str(tmp_path / "ca.pem"), str(tmp_path / "leaf.pem")], capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout + r.stderr


def _nc(ca):
    return x509.load_pem_x509_certificate(ca.bundle_pem(NOW)).extensions.get_extension_for_class(x509.NameConstraints)


def test_permitted_list_is_exactly_the_spec(ca):
    nc = _nc(ca)
    want_dns = {d for s in IDENTITIES.values() for d in s.dns}
    want_ip = {ipaddress.ip_network(a) for s in IDENTITIES.values() for a in s.ip}
    got = nc.value.permitted_subtrees
    assert {n.value for n in got if isinstance(n, x509.DNSName)} == want_dns
    assert {n.value for n in got if isinstance(n, x509.IPAddress)} == want_ip
    assert not [n for n in got if isinstance(n, x509.UniformResourceIdentifier)]  # a URI subtree breaks LiveKit's Rust TLS client
    assert len(got) == len(want_dns) + len(want_ip)
    assert nc.critical and not nc.value.excluded_subtrees
    assert not any(d.startswith("*") or d in ("", ".") or d.count(".") == 0 and d in ("localhost", "internal", "com") for d in want_dns)


def test_every_identity_issues_inside_the_constraints(ca, tmp_path):
    for s in IDENTITIES.values():
        for role in ("server", "client"):
            if getattr(s, role):
                code, out = _openssl_verify(tmp_path, ca, ca.issue(s, role, NOW))
                assert code == 0, (s.name, role, out)


def test_issuer_refuses_out_of_constraint_name(ca, monkeypatch):
    bad = IdentitySpec("memory", dns=("memory", "example.com"), server=True, client=True)
    monkeypatch.setitem(IDENTITIES, "memory", bad)  # a spec edited after the CA was cut: the CA certificate is the authority
    with pytest.raises(ValueError, match=r"example\.com.*outside the CA's name constraints"):
        ca.issue(bad, "server", NOW)
    badip = IdentitySpec("memory", dns=("memory",), ip=("10.0.0.5",), server=True, client=True)
    monkeypatch.setitem(IDENTITIES, "memory", badip)
    with pytest.raises(ValueError, match=r"10\.0\.0\.5.*outside"):
        ca.issue(badip, "server", NOW)


def test_openssl_rejects_out_of_constraint_leaf_and_accepts_in_constraint(ca, tmp_path):
    code, out = _openssl_verify(tmp_path, ca, issue_unchecked(ca, dns="example.com"))
    assert code != 0 and "permitted subtree violation" in out, out
    code, out = _openssl_verify(tmp_path, ca, issue_unchecked(ca, dns="callstate"))
    assert code == 0, out


def test_new_ca_builds_a_fresh_root_and_refuses_an_existing_one(tmp_path, monkeypatch):
    root = tmp_path / "v2"
    monkeypatch.setenv("SYNAPSE_PKI_DIR", str(root))
    assert pki_main(["new-ca"], now=NOW) == 0
    assert stat.S_IMODE(root.stat().st_mode) == 0o700 and stat.S_IMODE((root / "ca" / "ca.key").stat().st_mode) == 0o600
    assert sorted(p.name for p in (root / "live").iterdir()) == sorted(FOLDERS)
    assert pki_main(["new-ca"], now=NOW) == 1


def test_issuer_dns_match_has_a_dot_boundary(ca, monkeypatch):
    for name, ok in (("evilcallstate", False), ("xlocalhost", False), ("a.call.localhost", True), ("callstate", True), ("call.localhost", True), ("*.callstate", False)):
        spec = IdentitySpec("memory", dns=(name,), server=True, client=True)
        monkeypatch.setitem(IDENTITIES, "memory", spec)
        if ok:
            ca.issue(spec, "server", NOW)
        else:
            with pytest.raises(ValueError, match="outside the CA's name constraints"):
                ca.issue(spec, "server", NOW)


def test_issuer_checks_the_uri_host_against_the_ca(ca, monkeypatch):
    ca.issue(IDENTITIES["agent"], "client", NOW)
    monkeypatch.setattr("synapse.pki.local_ca.spiffe_id", lambda n: f"spiffe://evil.example/{n}")
    with pytest.raises(ValueError, match=r"URI host 'evil\.example'.*outside"):
        ca.issue(IDENTITIES["agent"], "client", NOW)
    monkeypatch.setattr("synapse.pki.local_ca.spiffe_id", lambda n: f"spiffe://xsynapse.internal/{n}")
    with pytest.raises(ValueError, match="outside"):
        ca.issue(IDENTITIES["agent"], "client", NOW)


def test_issuer_refuses_a_ca_without_constraints(tmp_path):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    n = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "old")])
    cert = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(key.public_key()).serial_number(1)
            .not_valid_before(NOW - timedelta(days=1)).not_valid_after(NOW + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(key, hashes.SHA256()))
    with pytest.raises(ValueError, match="no name constraints"):
        LocalCA(tmp_path, cert, key).issue(IDENTITIES["agent"], "client", NOW)


def _old_style_ca_dir(root):
    """A CA with DNS + IP name subtrees only, no URI. Written as ca/ca.key and ca/ca.crt."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from synapse.pki.local_ca import _key_pem, _pem, permitted_subtrees
    from synapse.pki.store import make_private_dir
    key = ec.generate_private_key(ec.SECP256R1())
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    n = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "Synapse local CA old")])
    permitted = [g for g in permitted_subtrees() if not isinstance(g, x509.UniformResourceIdentifier)]
    cert = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(key.public_key()).serial_number(7)
            .not_valid_before(NOW - BACKDATE).not_valid_after(NOW + timedelta(days=90))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=True)
            .add_extension(ski, critical=False).sign(key, hashes.SHA256()))
    make_private_dir(root / "ca")
    (root / "ca" / "ca.key").write_bytes(_key_pem(key))
    (root / "ca" / "ca.crt").write_bytes(_pem(cert))


def test_old_style_ca_without_uri_constraint_still_renews_and_validates(tmp_path, monkeypatch):
    root = tmp_path / "old"
    _old_style_ca_dir(root)
    monkeypatch.setenv("SYNAPSE_PKI_DIR", str(root))
    monkeypatch.setattr("synapse.pki.spec.LEAF_LIFETIME", timedelta(hours=336))
    monkeypatch.setattr("synapse.pki.local_ca.LEAF_LIFETIME", timedelta(hours=336))
    assert pki_main(["renew", "--force"], now=NOW) == 0
    assert sorted(p.name for p in (root / "live").iterdir()) == sorted(FOLDERS)
    for f in FOLDERS:
        r = subprocess.run(["openssl", "verify", "-no_check_time", "-CAfile", str(root / "live" / f / "ca.crt"), str(root / "live" / f / "tls.crt")], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (f, r.stdout + r.stderr)


def test_new_style_ca_still_refuses_a_foreign_uri_host(ca, monkeypatch):
    monkeypatch.setattr("synapse.pki.local_ca.spiffe_id", lambda n: f"spiffe://evil.example/{n}")
    with pytest.raises(ValueError, match="URI host 'evil.example'"):
        ca.issue(IDENTITIES["agent"], "client", NOW)


def test_watch_survives_an_os_error_in_a_pass(root, capsys, monkeypatch):
    pki_main(["init"], now=NOW)
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise PermissionError("denied")

    monkeypatch.setattr(pki, "renew", boom)
    pki.watch(root, 1, now_fn=lambda: NOW + timedelta(seconds=len(calls) * 60), sleep_fn=lambda _: None, iterations=3)
    assert len(calls) == 3
    assert "PermissionError: denied" in capsys.readouterr().out
