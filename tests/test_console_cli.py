"""Console command line: OpenAPI file freshness and the loopback-only serve."""
import pytest

from synapse.console import __main__ as cli


def test_committed_openapi_is_current():
    assert cli.openapi_check(), "openapi.json is stale: run python -m synapse.console openapi"


def test_openapi_check_fails_when_file_is_edited(tmp_path):
    p = tmp_path / "src" / "api" / "openapi.json"
    assert not cli.openapi_check(p)  # missing
    cli.openapi_write(p)
    assert cli.openapi_check(p)
    p.write_text(p.read_text().replace("health", "heal"))
    assert not cli.openapi_check(p)


def test_openapi_output_is_deterministic(tmp_path):
    p = tmp_path / "o.json"
    cli.openapi_write(p)
    text = p.read_text()
    assert text.endswith("}\n") and text.startswith('{\n  "')
    cli.openapi_write(p)
    assert p.read_text() == text
    assert "/api/health" in text and "/docs" not in text


def test_main_openapi_check_exit_codes(tmp_path, monkeypatch):
    p = tmp_path / "o.json"
    monkeypatch.setattr(cli, "OPENAPI_PATH", p)
    assert cli.main(["openapi", "--check"]) == 1
    assert cli.main(["openapi"]) == 0
    assert cli.main(["openapi", "--check"]) == 0


def test_serve_refuses_non_loopback(monkeypatch):
    called = []
    monkeypatch.setattr(cli.serving, "serve", lambda *a, **k: called.append(a))
    for host in ("::", "192.168.1.5", "example.com", "", "localhost"):
        with pytest.raises(SystemExit):
            cli.run_serve(host=host, port=8900)
    assert not called


def test_listen_host_comes_from_the_environment(monkeypatch, tmp_path, capsys):
    got = []
    monkeypatch.setattr(cli, "run_serve", lambda host=cli.LOOPBACK, port=8900: got.append((host, port)))
    monkeypatch.delenv("CONSOLE_LISTEN_HOST", raising=False)
    assert cli.main(["serve", "--port", "9"]) == 0 and got == [("127.0.0.1", 9)]
    monkeypatch.setenv("CONSOLE_LISTEN_HOST", "0.0.0.0")  # a container's published port reaches its own address
    assert cli.main(["serve", "--port", "9"]) == 0 and got[-1] == ("0.0.0.0", 9)
    monkeypatch.undo()


def test_run_serve_accepts_0_0_0_0_and_a_bad_value_names_the_variable(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(cli.serving, "serve", lambda app, host, port: called.append(host))
    monkeypatch.setenv("CONSOLE_WEB_DIR", str(tmp_path))
    cli.run_serve(host="0.0.0.0", port=9124)
    assert called == ["0.0.0.0"]
    monkeypatch.setenv("CONSOLE_LISTEN_HOST", "192.0.2.1")
    with pytest.raises(SystemExit) as e:
        cli.main(["serve", "--port", "9"])
    assert "CONSOLE_LISTEN_HOST" in str(e.value) and "192.0.2.1" not in str(e.value)


def test_serve_binds_loopback_and_reads_web_dir(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(cli.serving, "serve", lambda app, host, port: called.append((app, host, port)))
    monkeypatch.setenv("CONSOLE_WEB_DIR", str(tmp_path))
    assert cli.main(["serve", "--port", "9123"]) == 0
    assert called[0][1:] == ("127.0.0.1", 9123)


def test_serve_has_no_host_option():
    with pytest.raises(SystemExit):
        cli.main(["serve", "--host", "0.0.0.0"])
