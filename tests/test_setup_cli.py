import os
import stat
from pathlib import Path

from synapse.setup import cli
from tests.setup_helpers import make_ctx

REPO = Path(__file__).resolve().parents[1]


def test_cli_usage_error_is_2_and_unknown_command_is_2(tmp_path, capsys):
    ctx, _ = make_ctx(tmp_path)
    assert cli.main([], ctx) == 2
    assert cli.main(["bogus"], ctx) == 2
    assert cli.main(["doctor", "--nope"], ctx) == 2
    assert cli.main(["--help"], ctx) == 0


def test_wrapper_is_executable_and_execs_the_module():
    p = REPO / "scripts/synapse"
    assert p.stat().st_mode & stat.S_IXUSR and stat.S_IMODE(p.stat().st_mode) == 0o755
    text = p.read_text()
    assert text.startswith("#!/bin/sh")
    assert 'exec .venv/bin/python -m synapse.setup "$@"' in text and 'cd "$ROOT"' in text


def test_main_module_exits_with_the_cli_code():
    assert "sys.exit(main())" in (REPO / "synapse/setup/__main__.py").read_text()


def test_every_registered_subcommand_parses_to_a_run_callable(tmp_path):
    import argparse
    import importlib
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    for name in cli.MODULES:
        importlib.import_module(f"synapse.setup.{name}").add_parser(sub)
    for argv in (["doctor"], ["init"], ["rotate"], ["trust-ca"], ["status"], ["seed", "demo"], ["user", "add", "bob", "--role", "admin"], ["scratch-reset"], ["preflight"]):
        assert callable(p.parse_args(argv).run)
    assert sorted(sub.choices) == ["doctor", "init", "preflight", "rotate", "scratch-reset", "seed", "status", "trust-ca", "user"]
    ctx, _ = make_ctx(tmp_path)
    assert cli.main(["bogus"], ctx) == 2
