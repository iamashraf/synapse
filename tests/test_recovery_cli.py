import json
import os
import subprocess
import time

import pytest

from scripts import recovery_gate as cli
from synapse.recovery.policy import PolicyState

LABEL = "com.docker.compose.project.working_dir"


class FakeRunner:
    """`labels` are the compose working dirs podman reports for the live synapse containers."""

    def __init__(self, labels=()):
        self.calls, self.envs, self.labels = [], [], labels

    def run(self, argv, timeout, env=None, pass_fds=(), err=None):
        self.calls.append(argv)
        self.envs.append(env)
        if argv[:3] == ["podman", "ps", "-a"]:
            return 0, json.dumps([{"Names": [f"synapse-{n}-1"], "Labels": {LABEL: d}} for n, d in zip(("knowledge", "redis", "agent"), self.labels)])
        return 0, ""


def on(tmp_path):
    return FakeRunner([str(tmp_path / "deploy")] * 2)


@pytest.mark.parametrize("name", ["console", "demo-crm", "demo-delivery", "knowledge-2", "../x"])
def test_inject_refuses_everything_but_the_allow_list(tmp_path, name):
    r = FakeRunner()
    assert cli.main(["inject", name], runner=r, root=tmp_path) == 2
    assert r.calls == []


def test_inject_stops_the_allowed_container(tmp_path):
    r = FakeRunner()
    assert cli.main(["inject", "knowledge"], runner=r, root=tmp_path) == 0
    assert r.calls == [["podman", "stop", "synapse-knowledge-1"]]


def test_clear_removes_the_hold(tmp_path):
    state = tmp_path / "results/stack/recovery/state.json"
    PolicyState.load(state).hold("knowledge", "recovery_failed")
    assert cli.main(["clear", "knowledge"], runner=FakeRunner(), root=tmp_path) == 0
    assert not PolicyState.load(state).is_held("knowledge")


def test_serve_refuses_without_mtls(tmp_path, capsys):
    started = []
    rc = cli.main(["serve"], environ={}, root=tmp_path, serve_forever=started.append)
    assert rc == 2 and started == []
    assert "STACK_MTLS=1" in capsys.readouterr().err


def _serve(tmp_path, runner, *extra, environ=None):
    started = []
    rc = cli.main(["serve", "--port", "0", *extra], environ=environ or {"STACK_MTLS": "1"}, runner=runner, root=tmp_path,
                  serve_forever=started.append)
    return rc, started


def test_serve_preflight_runs_podman_compose_ls_with_the_recreate_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", "/var/folders/x/T/")
    r = on(tmp_path)
    rc, started = _run_serve(tmp_path, monkeypatch, r)
    assert rc == 0
    i = r.calls.index(["podman", "compose", "ls"])
    assert set(r.envs[i]) == {"PATH", "HOME", "TMPDIR", "STACK_MTLS", "STACK_CHOICE_DIR"} and r.envs[i]["TMPDIR"] == "/var/folders/x/T/"
    started[0].server_close()


@pytest.mark.parametrize("mode,words", [("code", "exit 1"), ("timeout", "timed out"), ("oserror", "not run")])
def test_serve_preflight_failure_exits_2_without_starting(tmp_path, monkeypatch, capsys, mode, words):
    class Bad(FakeRunner):
        def run(self, argv, timeout, env=None, pass_fds=(), err=None):
            if argv[:3] == ["podman", "compose", "ls"]:
                if mode == "timeout":
                    raise subprocess.TimeoutExpired(argv, timeout)
                if mode == "oserror":
                    raise FileNotFoundError("podman")
                err is not None and err.append("no such file TOKEN=hunter2")
                return 1, ""
            return super().run(argv, timeout, env, pass_fds, err)

    rc, started = _run_serve(tmp_path, monkeypatch, Bad([str(tmp_path / "deploy")] * 2))
    out = capsys.readouterr().err
    assert rc == 2 and started == [] and "podman compose" in out and words in out and "hunter2" not in out


def test_subprocess_runner_returns_the_last_non_empty_stderr_line(tmp_path):
    err = []
    code, out = cli.SubprocessRunner(tmp_path).run(["sh", "-c", "echo o; echo first >&2; echo last >&2; echo >&2; exit 3"], 5, err=err)
    assert (code, out.strip(), err) == (3, "o", ["last"])


def test_serve_dry_run_reaches_deps_and_never_recreates(tmp_path, monkeypatch):
    real = cli.make_server
    seen = []
    monkeypatch.setattr(cli, "make_server", lambda folder, port, deps: seen.append(folder) or real(None, 0, deps))  # no certs in a tmp root
    r = on(tmp_path)
    rc, started = _serve(tmp_path, r, "--dry-run")
    assert rc == 0
    (server,) = started
    d = server.deps
    assert d.dry_run is True and seen == [tmp_path / ".pki/live/recovery-server"] and d.stop_file == tmp_path / "results/stack/recovery/STOP"
    assert d.recover("knowledge", d.dry_run).ok
    assert any("precheck" in c for c in r.calls) and not any("recreate" in c for c in r.calls)
    assert d.mono is time.monotonic
    server.server_close()


def _run_serve(tmp_path, monkeypatch, runner, *extra):
    real = cli.make_server
    monkeypatch.setattr(cli, "make_server", lambda folder, port, deps: real(None, 0, deps))
    return _serve(tmp_path, runner, *extra)


@pytest.mark.parametrize("labels", [["/elsewhere/deploy"], ["{root}/deploy", "/elsewhere/deploy"], []])
def test_serve_refuses_a_root_that_does_not_own_the_live_stack(tmp_path, monkeypatch, capsys, labels):
    rc, started = _run_serve(tmp_path, monkeypatch, FakeRunner([x.format(root=tmp_path) for x in labels]))
    assert rc == 2 and started == []
    assert "stack root" in capsys.readouterr().err


@pytest.mark.parametrize("label", ["{root}/deploy", "{root}"])
def test_serve_accepts_the_root_that_owns_the_live_stack(tmp_path, monkeypatch, label):
    rc, started = _run_serve(tmp_path, monkeypatch, FakeRunner([label.format(root=tmp_path.resolve())]))
    assert rc == 0
    started[0].server_close()


def test_there_is_no_flag_to_skip_the_root_check(tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["serve", "--allow-root-mismatch"], environ={"STACK_MTLS": "1"}, runner=FakeRunner(), root=tmp_path)


def test_a_non_dict_labels_value_is_refused_not_a_traceback(tmp_path, monkeypatch, capsys):
    class Odd(FakeRunner):
        def run(self, argv, timeout, env=None, pass_fds=(), err=None):
            if argv[:3] == ["podman", "ps", "-a"]:
                return 0, json.dumps([{"Names": ["synapse-knowledge-1"], "Labels": ["x"]}])
            return super().run(argv, timeout, env, pass_fds, err)

    rc, started = _run_serve(tmp_path, monkeypatch, Odd())
    assert rc == 2 and started == [] and "stack root" in capsys.readouterr().err


def test_the_gate_measures_with_a_monotonic_clock(tmp_path, monkeypatch):
    rc, started = _run_serve(tmp_path, monkeypatch, on(tmp_path))
    assert started[0].deps.recover.keywords["clock"] is time.monotonic
    started[0].server_close()


def test_a_timeout_returns_even_when_a_process_in_another_session_keeps_the_pipe(tmp_path, clock_bound):
    held = "import os,time; os.setsid(); time.sleep(20)"
    t = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        cli.SubprocessRunner(tmp_path).run(["sh", "-c", f"python3 -c '{held}' & wait"], 1)
    assert not clock_bound or time.monotonic() - t < 7


def test_the_gate_recreates_with_a_private_copy_of_the_choices(tmp_path, monkeypatch):
    mine = tmp_path / "results/stack"
    mine.mkdir(parents=True)
    (mine / "choice.STACK_OTEL").write_text("1")
    r = on(tmp_path)
    rc, started = _run_serve(tmp_path, monkeypatch, r)
    assert rc == 0
    started[0].deps.recover("knowledge", True)
    private = tmp_path / "results/stack/recovery/choices"
    assert r.envs[-1]["STACK_CHOICE_DIR"] == str(private) and (private / "choice.STACK_OTEL").read_text() == "1"
    (private / "choice.STACK_OTEL").write_text("0")
    assert (mine / "choice.STACK_OTEL").read_text() == "1"
    started[0].server_close()


def test_subprocess_runner_replaces_the_env_and_passes_the_fd(tmp_path):
    r = cli.SubprocessRunner(tmp_path)
    rfd, wfd = os.pipe()
    code, out = r.run(["sh", "-c", "echo $FOO${HOME-unset}; echo hi >&%d" % wfd], 5, env={"PATH": os.environ["PATH"], "FOO": "x"}, pass_fds=(wfd,))
    os.close(wfd)
    assert (code, out) == (0, "xunset\n") and os.read(rfd, 10) == b"hi\n"
    os.close(rfd)


def test_a_timeout_kills_the_whole_process_group(tmp_path):
    pidfile = tmp_path / "pid"
    with pytest.raises(subprocess.TimeoutExpired):
        cli.SubprocessRunner(tmp_path).run(["sh", "-c", f"sleep 60 & echo $! > {pidfile}; wait"], 1)
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    pytest.fail("the grandchild survived the timeout")


@pytest.mark.parametrize("extra, want", [((), 6.0), (("--max-swap-gb", "8"), 8.0)])
def test_max_swap_gb_defaults_to_6_and_reaches_deps(tmp_path, monkeypatch, extra, want):
    monkeypatch.setattr(cli, "make_server", lambda folder, port, deps: __import__("types").SimpleNamespace(deps=deps))
    rc, (server,) = _serve(tmp_path, on(tmp_path), *extra)
    assert rc == 0 and server.deps.max_swap_gb == want


@pytest.mark.parametrize("value", ["11", "0.5", "nan", "10.1"])
def test_max_swap_gb_outside_1_to_10_exits_2(tmp_path, value, capsys):
    rc, started = _serve(tmp_path, on(tmp_path), "--max-swap-gb", value)
    assert rc == 2 and started == [] and "--max-swap-gb" in capsys.readouterr().err
