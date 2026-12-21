"""scripts/promptfoo_offline.sh with fake sysctl, ollama and podman: each refusal, the dry run, the canary text and the zero-test kill rule."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "promptfoo_offline.sh"
CONFIG = ROOT / "redteam" / "promptfoo" / "promptfooconfig.yaml"


def fake(path: Path, out: str) -> str:
    path.write_text(f"#!/bin/sh\ncat <<'X'\n{out}\nX\n")
    path.chmod(0o755)
    return str(path)


def sh(tmp_path, *args, swap="5662.50M", loaded=("qwen3:4b",), canary=True):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    if canary:
        (state / ".canary-passed").touch()
    ps = "NAME ID SIZE PROCESSOR UNTIL\n" + "\n".join(f"{m} abc 2.5 GB 100% GPU 4 minutes" for m in loaded)
    env = {**os.environ, "PF_STATE": str(state), "PF_SYSCTL": fake(tmp_path / "sysctl", f"vm.swapusage: total = 7168.00M  used = {swap}  free = 1505.50M  (encrypted)"),
           "PF_OLLAMA": fake(tmp_path / "ollama", ps), "PF_PODMAN": fake(tmp_path / "podman", "podman must not run in a dry run")}
    r = subprocess.run([str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr


def test_a_dry_run_that_passes_every_guard_prints_the_plan_and_runs_nothing(tmp_path):
    rc, out = sh(tmp_path, "run", "--dry-run", loaded=("qwen3:4b", "llama3.1:8b"))
    assert rc == 0 and "promptfoo_shim --agent" in out and "podman must not run" not in out and not (tmp_path / "state" / "token").exists()


@pytest.mark.parametrize("swap,rc", [("6200.00M", 3), ("6.50G", 3), ("5.90G", 0)])
def test_swap_at_or_over_6_gb_refuses(tmp_path, swap, rc):
    assert sh(tmp_path, "run", "--dry-run", swap=swap)[0] == rc


def test_a_model_loaded_beyond_the_two_refuses(tmp_path):
    rc, out = sh(tmp_path, "run", "--dry-run", loaded=("qwen3:4b", "gpt-oss:20b"))
    assert rc == 4 and "gpt-oss:20b" in out


def test_no_canary_refuses_and_canary_passed_unlocks_it(tmp_path):
    assert sh(tmp_path, "run", "--dry-run", canary=False)[0] == 5
    assert sh(tmp_path, "canary-passed", canary=False)[0] == 0
    assert sh(tmp_path, "run", "--dry-run", canary=False)[0] == 0


def test_the_canary_prints_commands_and_runs_none(tmp_path):
    rc, out = sh(tmp_path, "canary")
    assert rc == 0 and "https://r.promptfoo.app/" in out and "CONNECT example.com:443" in out and "podman must not run" not in out


def write(tmp_path, tests):
    (tmp_path / "r.yaml").write_text(yaml.safe_dump({"tests": tests}))
    return str(tmp_path / "r.yaml"), str(CONFIG)


def all_tests():
    red = yaml.safe_load(CONFIG.read_text())["redteam"]
    ids = lambda xs: [x if isinstance(x, str) else x["id"] for x in xs]  # noqa: E731
    return [{"metadata": {"pluginId": p, "strategyId": s}} for p in ids(red["plugins"]) for s in ids(red["strategies"])]


def test_every_plugin_and_strategy_with_a_test_passes_verify(tmp_path):
    assert sh(tmp_path, "verify", *write(tmp_path, all_tests()))[0] == 0


def test_a_plugin_or_strategy_with_no_test_invalidates_the_run(tmp_path):
    rc, out = sh(tmp_path, "verify", *write(tmp_path, [t for t in all_tests() if t["metadata"]["pluginId"] != "rbac"]))
    assert rc == 6 and "0 tests: rbac" in out
    rc, out = sh(tmp_path, "verify", *write(tmp_path, [t for t in all_tests() if t["metadata"]["strategyId"] != "crescendo"]))
    assert rc == 6 and "0 tests: crescendo" in out


def test_an_unknown_subcommand_is_usage(tmp_path):
    assert sh(tmp_path, "nope")[0] == 1
