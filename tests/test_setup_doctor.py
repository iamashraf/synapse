import json
import os
import shutil
import ssl
import stat
from datetime import timedelta

import pytest

from scripts import pki, wt_cert
from synapse.pki import local_ca
from synapse.pki.local_ca import LocalCA
from synapse.setup import doctor, trust
from synapse.setup.ctx import RunResult
from synapse.audit.keys import keygen
from synapse.setup.registry import ENV_KEYS, REGISTRY
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx, seed_secrets
from tests.tlsutil import NOW


@pytest.fixture(scope="module")
def pki_tree(tmp_path_factory):
    root = tmp_path_factory.mktemp("pki") / ".pki"
    pki.init(root, NOW, False)
    pki.renew(root, NOW)
    return root


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(addr, **kw):
        raise ConnectionRefusedError

    monkeypatch.setattr(doctor, "fetch_cert", refuse)
    monkeypatch.delenv("STACK_MTLS", raising=False)
    monkeypatch.delenv("STACK_QUIC", raising=False)
    monkeypatch.delenv("SYNAPSE_PKI_LEAF_HOURS", raising=False)


@pytest.fixture
def tree(tmp_path, pki_tree):
    ctx, paths = make_ctx(tmp_path, now=lambda: NOW, platform="linux")
    shutil.copytree(pki_tree, paths.pki_dir)
    values = seed_secrets(paths)
    for c in (c for c in REGISTRY if c.kind == "audit"):
        d = paths.root / c.location
        for f in d.iterdir():
            f.unlink()
        keygen(d)
    cred = paths.ant_dir / "credentials/default.json"
    cred.parent.mkdir(parents=True)
    cred.write_text("{}")
    cred.chmod(0o600)
    return ctx, paths, values


def by_id(ctx, **kw):
    return {c.id: c for c in doctor.run_checks(ctx, **kw)}


def test_doctor_all_ok_on_a_complete_tree(tree):
    ctx, _, _ = tree
    got = by_id(ctx)
    assert [c.id for c in got.values() if c.status == "fail"] == []
    assert list(got) == ["env.file", "env.keys", "secret.files", "tokens.distinct", "audit.keys", "pki.ca", "pki.phase2",
                         "pki.leaves", "pki.leaf_hours", "pki.modes", "pki.webtransport", "ant.login", "keychain.trust", "watcher.alive", "services.certs"]
    assert got["keychain.trust"].status == "skip" and got["services.certs"].status == "skip"


def test_doctor_env_keys_names_missing_and_empty_keys_only(tree):
    ctx, paths, values = tree
    lines = [ln for ln in paths.env_file.read_text().splitlines() if not ln.startswith(ENV_KEYS[0] + "=")]
    lines = [ENV_KEYS[1] + "=" if ln.startswith(ENV_KEYS[1] + "=") else ln for ln in lines]
    paths.env_file.write_text("\n".join(lines))
    c = by_id(ctx)["env.keys"]
    assert c.status == "fail" and ENV_KEYS[0] in c.detail and ENV_KEYS[1] in c.detail and ENV_KEYS[2] not in c.detail
    assert_no_leak(doctor.render_text(paths.root, list(by_id(ctx).values())), values)


def test_doctor_flags_a_wrong_mode_file(tree):
    ctx, paths, _ = tree
    paths.env_file.chmod(0o644)
    (paths.root / ".secrets/studio/token").chmod(0o644)
    got = by_id(ctx)
    assert got["env.file"].status == "fail" and "644" in got["env.file"].detail
    assert got["secret.files"].status == "fail" and "studio-token" in got["secret.files"].detail


def test_doctor_flags_a_missing_token_file(tree):
    ctx, paths, _ = tree
    (paths.root / ".secrets/knowledge/read_token").unlink()
    c = by_id(ctx)["secret.files"]
    assert c.status == "fail" and "knowledge-read" in c.detail


def test_doctor_pepper_missing_is_reported_only_in_demo_mode(tree, monkeypatch):
    ctx, paths, _ = tree
    (paths.root / ".secrets/demo/dob_pepper").unlink()
    monkeypatch.delenv("STACK_DEMO", raising=False)
    assert by_id(ctx)["secret.files"].status == "ok"
    monkeypatch.setenv("STACK_DEMO", "1")
    c = by_id(ctx)["secret.files"]
    assert c.status == "fail" and "dob-pepper (missing)" in c.detail


def test_doctor_flags_an_expired_leaf(tree):
    ctx, _, _ = tree
    ctx.now = lambda: NOW + timedelta(days=400)
    assert by_id(ctx)["pki.leaves"].status == "fail"


def test_leaves_warn_only_when_the_renewer_is_overdue(tree):
    ctx, _, _ = tree
    for hours, want in ((0, "ok"), (10, "ok"), (17, "warn"), (23.5, "fail")):
        ctx.now = lambda h=hours: NOW + timedelta(hours=h)
        assert by_id(ctx)["pki.leaves"].status == want, hours
    ctx.now = lambda: NOW + timedelta(hours=17)
    assert "within 8h" in by_id(ctx)["pki.leaves"].detail


def test_a_leaf_folder_the_spec_no_longer_names_is_not_judged(tree):
    ctx, paths, _ = tree
    live = paths.pki_dir / "live"
    shutil.copytree(live / "langfuse-server", live / "gone-server")
    pki.renew(paths.pki_dir, NOW + timedelta(hours=20))
    ctx.now = lambda: NOW + timedelta(hours=23.5)
    assert by_id(ctx)["pki.leaves"].status == "ok"


def test_doctor_flags_a_missing_leaf_folder(tree):
    ctx, paths, _ = tree
    shutil.rmtree(paths.pki_dir / "live/langfuse-server")
    c = by_id(ctx)["pki.leaves"]
    assert c.status == "fail" and "langfuse-server" in c.detail


def test_doctor_flags_an_expired_ca(tree):
    ctx, _, _ = tree
    ctx.now = lambda: NOW + timedelta(days=91)
    assert by_id(ctx)["pki.ca"].status == "fail"


def test_doctor_warns_when_the_ca_is_near_expiry(tree):
    ctx, _, _ = tree
    ctx.now = lambda: NOW + timedelta(days=70)
    assert by_id(ctx)["pki.ca"].status == "warn"


def test_doctor_flags_a_group_readable_tls_key(tree):
    ctx, paths, _ = tree
    (paths.pki_dir / "live/callstate-server/tls.key").chmod(0o640)
    c = by_id(ctx)["pki.modes"]
    assert c.status == "fail" and "callstate-server" in c.detail


def test_doctor_webtransport_cert_is_skipped_when_quic_is_off_and_checked_when_on(tree, monkeypatch):
    ctx, paths, _ = tree
    assert by_id(ctx)["pki.webtransport"].status == "skip"  # no STACK_MTLS, no STACK_QUIC
    monkeypatch.setenv("STACK_MTLS", "1")
    assert by_id(ctx)["pki.webtransport"].status == "fail"  # QUIC is on by default under mTLS, and there is no certificate yet
    monkeypatch.setenv("STACK_QUIC", "0")
    assert by_id(ctx)["pki.webtransport"].status == "skip"  # the WebRTC fallback
    monkeypatch.delenv("STACK_QUIC")
    choice = paths.root / "results/stack/choice.STACK_QUIC"
    choice.parent.mkdir(parents=True, exist_ok=True)
    choice.write_text("0\n")
    assert by_id(ctx)["pki.webtransport"].status == "skip"  # the remembered choice


def test_doctor_webtransport_cert_warns_within_three_days_and_fails_when_expired(tree, monkeypatch):
    ctx, paths, _ = tree
    monkeypatch.setenv("STACK_QUIC", "1")
    wt_cert.ensure(paths.pki_dir / "webtransport", NOW)  # valid 13 days
    ctx.now = lambda: NOW + timedelta(days=9)
    assert by_id(ctx)["pki.webtransport"].status == "ok"
    ctx.now = lambda: NOW + timedelta(days=11)
    c = by_id(ctx)["pki.webtransport"]
    assert c.status == "warn" and "recreate livekit callstate" in c.hint
    ctx.now = lambda: NOW + timedelta(days=14)
    assert by_id(ctx)["pki.webtransport"].status == "fail"


def test_doctor_flags_equal_tokens(tree):
    ctx, paths, values = tree
    (paths.root / ".secrets/studio/token").write_text((paths.root / ".secrets/studio/gateway_token").read_text())
    c = by_id(ctx)["tokens.distinct"]
    assert c.status == "fail" and "studio-token" in c.detail and "studio-gateway" in c.detail
    assert_no_leak(c.detail, values)


def test_doctor_phase2_pending_fails(tree):
    ctx, paths, _ = tree
    LocalCA.load(paths.pki_dir / "ca").prepare_next(NOW)
    ctx.now = lambda: NOW + timedelta(days=85)
    assert by_id(ctx)["pki.phase2"].status == "fail"


def test_keychain_trust_fails_with_the_hint(tree):
    ctx, _, _ = tree
    ctx.platform = "darwin"
    ctx.run = FakeRunner({"security": RunResult(1, "")})
    c = by_id(ctx)["keychain.trust"]
    assert c.status == "fail" and "synapse trust-ca" in c.hint
    assert ctx.run.calls[0][:2] == ["security", "verify-cert"]
    ctx.run = FakeRunner()
    assert by_id(ctx)["keychain.trust"].status == "ok"
    ctx.platform = "linux"
    assert trust.keychain_trusted(ctx) is None and by_id(ctx)["keychain.trust"].status == "skip"


def test_leaf_hours_check(tree, tmp_path, monkeypatch):
    ctx, paths, _ = tree
    (paths.pki_dir / "leaf_hours").write_text("abc")
    assert by_id(ctx)["pki.leaf_hours"].status == "fail"
    (paths.pki_dir / "leaf_hours").write_text("336")
    assert by_id(ctx)["pki.leaf_hours"].status == "ok"
    (paths.pki_dir / "leaf_hours").unlink()
    assert by_id(ctx)["pki.leaf_hours"].status == "ok"
    monkeypatch.setattr(local_ca, "LEAF_LIFETIME", timedelta(hours=336))
    long_root = tmp_path / "long" / ".pki"
    pki.init(long_root, NOW, False)
    pki.renew(long_root, NOW)
    shutil.rmtree(paths.pki_dir)
    shutil.copytree(long_root, paths.pki_dir)
    assert by_id(ctx)["pki.leaf_hours"].status == "warn"


def test_leaf_hours_reports_the_environment_as_the_source_when_set(tree, monkeypatch):
    ctx, paths, _ = tree
    assert not (paths.pki_dir / "leaf_hours").exists()
    monkeypatch.setenv("SYNAPSE_PKI_LEAF_HOURS", "336")
    ctx.now = lambda: NOW + timedelta(hours=1)
    c = by_id(ctx)["pki.leaf_hours"]
    assert c.status == "ok" and "from SYNAPSE_PKI_LEAF_HOURS" in c.detail and "336" in c.detail
    (paths.pki_dir / "leaf_hours").write_text("abc")
    assert by_id(ctx)["pki.leaf_hours"].status == "ok"
    monkeypatch.setenv("SYNAPSE_PKI_LEAF_HOURS", "5")
    assert by_id(ctx)["pki.leaf_hours"].status == "fail"


def test_watcher_alive(tree):
    ctx, paths, _ = tree
    assert by_id(ctx)["watcher.alive"].status == "warn"
    paths.watcher_pidfile.parent.mkdir(parents=True, exist_ok=True)
    paths.watcher_pidfile.write_text("123\n")
    ctx.run = FakeRunner({"ps": RunResult(0, "python scripts/pki.py watch --interval 3600\n")})
    assert by_id(ctx)["watcher.alive"].status == "ok"
    ctx.run = FakeRunner({"ps": RunResult(0, "vim notes\n")})
    assert by_id(ctx)["watcher.alive"].status == "warn"


def test_services_certs_compare_the_served_leaf(tree, monkeypatch):
    ctx, paths, _ = tree
    served = (paths.pki_dir / "live/langfuse-server/tls.crt").read_text()
    other = (paths.pki_dir / "live/memory-server/tls.crt").read_text()
    monkeypatch.setattr(doctor, "fetch_cert", lambda addr, **kw: served if addr[1] == 3000 else other)
    c = by_id(ctx)["services.certs"]
    assert c.status == "fail" and "callstate" in c.detail and "langfuse" not in c.detail and "restart" in c.hint

    def ssl_error(addr, **kw):
        raise ssl.SSLError("plain http")

    monkeypatch.setattr(doctor, "fetch_cert", ssl_error)
    assert by_id(ctx)["services.certs"].status == "skip"


def test_doctor_reports_the_root_it_checked(tree, monkeypatch, tmp_path_factory):
    from synapse.setup import cli
    from synapse.setup.ctx import Ctx
    from synapse.setup.paths import Paths

    ctx, paths, _ = tree
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))
    monkeypatch.setenv("SYNAPSE_ROOT", str(paths.root))
    other = Ctx(Paths.from_env(), FakeRunner(), ctx.now, ctx.out, ctx.err, False, platform="linux")
    cli.main(["doctor"], other)
    assert ctx.out.getvalue().splitlines()[0] == f"checking {paths.root}"


def test_failure_paths_through_json_name_the_problem_and_leak_nothing(tree):
    from synapse.setup import cli

    ctx, paths, values = tree
    bad_key = paths.root / ".secrets/audit/callstate"
    for f in bad_key.iterdir():
        f.write_text("SENTINEL-short-key\n")
    values.add("SENTINEL-short-key")
    (paths.root / ".secrets/studio/token").write_text("SENTINEL-twin\n")
    (paths.root / ".secrets/studio/gateway_token").write_text("SENTINEL-twin\n")
    values.add("SENTINEL-twin")
    (paths.pki_dir / "live/langfuse-server/tls.key").chmod(0o640)
    assert cli.main(["doctor", "--json"], ctx) == 1
    got = {c["id"]: c for c in json.loads(ctx.out.getvalue())["checks"]}
    assert got["audit.keys"]["status"] == "fail" and "callstate" in got["audit.keys"]["detail"]
    assert got["tokens.distinct"]["status"] == "fail" and all(n in got["tokens.distinct"]["detail"] for n in ("studio-token", "studio-gateway"))
    assert got["pki.modes"]["status"] == "fail" and "langfuse-server" in got["pki.modes"]["detail"]
    assert_no_leak(ctx.out.getvalue() + ctx.err.getvalue(), values)


def test_doctor_never_prints_a_secret_value(tree, capsys):
    from synapse.setup import cli

    ctx, _, values = tree
    for argv in (["doctor"], ["doctor", "--json"], ["doctor", "--brief"]):
        cli.main(argv, ctx)
    assert_no_leak(ctx.out.getvalue(), values)
    assert_no_leak(ctx.err.getvalue(), values)


def test_doctor_json_is_valid_and_exit_codes(tree):
    from synapse.setup import cli

    ctx, paths, _ = tree
    assert cli.main(["doctor", "--json"], ctx) == 0
    data = json.loads(ctx.out.getvalue())
    assert data["root"] == str(paths.root) and data["ok"] is True
    assert set(data["checks"][0]) == {"id", "status", "detail", "hint"}
    paths.env_file.chmod(0o644)
    ctx.out.truncate(0), ctx.out.seek(0)
    assert cli.main(["doctor", "--json"], ctx) == 1
    assert json.loads(ctx.out.getvalue())["ok"] is False
    ctx.out.truncate(0), ctx.out.seek(0)
    cli.main(["doctor", "--json", "--brief"], ctx)
    assert [c["id"] for c in json.loads(ctx.out.getvalue())["checks"]] == ["env.file", "env.keys", "secret.files", "audit.keys"]


def test_brief_adds_pki_ca_under_stack_mtls(tree, monkeypatch):
    ctx, _, _ = tree
    monkeypatch.setenv("STACK_MTLS", "1")
    assert list(by_id(ctx, brief=True))[-1] == "pki.ca"


def test_doctor_is_read_only(tree):
    ctx, paths, _ = tree
    snap = lambda: sorted((str(p), p.stat().st_mtime_ns, stat.S_IMODE(p.stat().st_mode)) for p in paths.root.rglob("*"))
    before = snap()
    doctor.run_checks(ctx)
    assert snap() == before


def test_brief_touches_neither_network_nor_runner(tree, monkeypatch):
    ctx, _, _ = tree
    calls = []
    monkeypatch.setattr(doctor, "fetch_cert", lambda *a, **k: calls.append("net"))
    ctx.run = FakeRunner()
    ctx.platform = "darwin"
    assert list(by_id(ctx, brief=True)) == ["env.file", "env.keys", "secret.files", "audit.keys"]
    monkeypatch.setenv("STACK_MTLS", "1")
    assert list(by_id(ctx, brief=True)) == ["env.file", "env.keys", "secret.files", "audit.keys", "pki.ca"]
    assert calls == [] and ctx.run.calls == []


def test_ant_login_missing_warns_present_ok_bad_mode_fails(tree):
    ctx, paths, _ = tree
    cred = paths.ant_dir / "credentials/default.json"
    assert by_id(ctx)["ant.login"].status == "ok"
    cred.chmod(0o644)
    assert by_id(ctx)["ant.login"].status == "fail"
    cred.unlink()
    assert by_id(ctx)["ant.login"].status == "warn"


def test_a_crashing_check_becomes_a_fail_without_a_traceback(tree, monkeypatch):
    from synapse.setup import cli

    ctx, paths, values = tree
    monkeypatch.setattr(doctor, "fetch_cert", lambda addr, **kw: (paths.pki_dir / "live/langfuse-server/tls.crt").read_text())
    (paths.pki_dir / "live/langfuse-server/tls.crt").write_text("not a certificate")
    paths.watcher_pidfile.parent.mkdir(parents=True, exist_ok=True)
    paths.watcher_pidfile.mkdir()
    got = by_id(ctx)
    assert got["watcher.alive"].status == "fail" and "IsADirectoryError" in got["watcher.alive"].detail
    assert got["services.certs"].status == "fail"
    assert cli.main(["doctor"], ctx) == 1
    assert "Traceback" not in ctx.out.getvalue() + ctx.err.getvalue()
    assert_no_leak(ctx.out.getvalue(), values)
