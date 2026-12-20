import pytest

from scripts import recovery_gate as cli
from synapse.recovery.policy import PolicyState


class FakeRunner:
    def __init__(self):
        self.calls = []

    def run(self, argv, timeout):
        self.calls.append(argv)
        return 0, ""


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


def test_serve_dry_run_reaches_deps_and_never_recreates(tmp_path, monkeypatch):
    real = cli.make_server
    seen = []
    monkeypatch.setattr(cli, "make_server", lambda folder, port, deps: seen.append(folder) or real(None, 0, deps))  # no certs in a tmp root
    r, started = FakeRunner(), []
    rc = cli.main(["serve", "--dry-run", "--port", "0"], environ={"STACK_MTLS": "1"}, runner=r, root=tmp_path,
                  serve_forever=started.append)
    assert rc == 0
    (server,) = started
    d = server.deps
    assert d.dry_run is True and seen == [tmp_path / ".pki/live/recovery-server"] and d.stop_file == tmp_path / "results/stack/recovery/STOP"
    assert d.recover("knowledge", d.dry_run).ok
    assert any("precheck" in c for c in r.calls) and not any("recreate" in c for c in r.calls)
    server.server_close()
