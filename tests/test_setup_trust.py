import os
import shlex
import subprocess

from synapse.setup import cli
from synapse.setup.ctx import RunResult
from synapse.setup.trust import trust_command
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx, seed_secrets

KEYCHAIN = os.path.expanduser("~/Library/Keychains/login.keychain-db")


def _ca(paths):
    (paths.pki_dir / "ca").mkdir(parents=True)
    (paths.pki_dir / "ca/ca.crt").write_text("CERT")


def _runner(trusted=False, add_rc=0):
    def answer(argv):
        if argv[:2] == ["security", "verify-cert"]:
            return RunResult(0 if trusted else 1, "")
        return RunResult(add_rc, "")
    return FakeRunner(answer)


def _calls(r, name):
    return [c for c in r.calls if name in c]


def test_trust_ca_prints_and_does_not_run_without_yes(tmp_path):
    r = _runner()
    ctx, paths = make_ctx(tmp_path, r, platform="darwin")
    _ca(paths)
    assert cli.main(["trust-ca"], ctx) == 0
    out = ctx.out.getvalue()
    assert shlex.join(trust_command(paths)) in out
    assert "run it yourself, or re-run with --yes" in out
    assert not _calls(r, "add-trusted-cert")


def test_trust_ca_yes_runs_exactly_the_login_keychain_command(tmp_path):
    r = _runner()
    ctx, paths = make_ctx(tmp_path, r, platform="darwin")
    _ca(paths)
    assert cli.main(["trust-ca", "--yes"], ctx) == 0
    assert _calls(r, "add-trusted-cert") == [[
        "security", "add-trusted-cert", "-p", "ssl", "-r", "trustRoot", "-k", KEYCHAIN, str(paths.pki_dir / "ca/ca.crt")]]
    assert not any("sudo" in a for c in r.calls for a in c)


def test_trust_ca_yes_failure_is_rc_1(tmp_path):
    ctx, paths = make_ctx(tmp_path, _runner(add_rc=1), platform="darwin")
    _ca(paths)
    assert cli.main(["trust-ca", "--yes"], ctx) == 1


def test_trust_ca_already_trusted_is_a_noop(tmp_path):
    r = _runner(trusted=True)
    ctx, paths = make_ctx(tmp_path, r, platform="darwin")
    _ca(paths)
    assert cli.main(["trust-ca", "--yes"], ctx) == 0
    assert "already trusted" in ctx.out.getvalue()
    assert not _calls(r, "add-trusted-cert")


def test_trust_ca_without_a_ca_is_rc_1(tmp_path):
    ctx, _ = make_ctx(tmp_path, _runner(), platform="darwin")
    assert cli.main(["trust-ca", "--yes"], ctx) == 1
    assert "synapse init" in ctx.err.getvalue()


def test_trust_ca_off_macos_prints_command_rc_3(tmp_path):
    r = _runner()
    ctx, paths = make_ctx(tmp_path, r, platform="linux")
    _ca(paths)
    assert cli.main(["trust-ca", "--yes"], ctx) == 3
    text = ctx.out.getvalue() + ctx.err.getvalue()
    assert "macOS" in text and "add-trusted-cert" in text
    assert not r.calls


def test_trust_command_uses_the_current_ca_path_after_a_roll(tmp_path):
    _, paths = make_ctx(tmp_path)
    assert trust_command(paths)[-1] == str(paths.pki_dir / "ca" / "ca.crt")
    assert trust_command(paths)[:6] == ["security", "add-trusted-cert", "-p", "ssl", "-r", "trustRoot"]


def test_trust_ca_output_has_no_secret_values(tmp_path):
    ctx, paths = make_ctx(tmp_path, _runner(), platform="darwin")
    values = seed_secrets(paths)
    _ca(paths)
    cli.main(["trust-ca"], ctx)
    assert_no_leak(ctx.out.getvalue() + ctx.err.getvalue(), values)


def test_printed_command_round_trips_with_a_space_in_the_path(tmp_path):
    ctx, paths = make_ctx(tmp_path / "my dir", _runner(), platform="darwin")
    _ca(paths)
    assert cli.main(["trust-ca"], ctx) == 0
    line = next(l for l in ctx.out.getvalue().splitlines() if l.startswith("security "))
    assert shlex.split(line) == trust_command(paths)


def _failing(effect):
    def answer(argv):
        if argv[:2] == ["security", "verify-cert"]:
            return RunResult(1, "")
        if isinstance(effect, Exception):
            raise effect
        return effect
    return FakeRunner(answer)


def test_yes_failures_are_rc_1_with_a_message_and_no_traceback(tmp_path):
    for i, effect in enumerate((subprocess.TimeoutExpired(["security"], 120), FileNotFoundError("security"), RunResult(1, "SecKeychain failed at /x/ca.crt"))):
        ctx, paths = make_ctx(tmp_path / str(i), _failing(effect), platform="darwin")
        _ca(paths)
        values = seed_secrets(paths)
        assert cli.main(["trust-ca", "--yes"], ctx) == 1
        err = ctx.err.getvalue()
        assert err.strip() and "Traceback" not in err
        if isinstance(effect, Exception):
            assert type(effect).__name__ in err
        else:
            assert "SecKeychain failed" in err
        assert_no_leak(ctx.out.getvalue() + err, values)
