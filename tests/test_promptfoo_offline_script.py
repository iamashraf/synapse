"""scripts/promptfoo_offline.sh with fake sysctl, ollama, podman, curl and python: each refusal, the dry run, the canary text, the exit codes
of a full run (0, 100, a real failure) and the zero-test kill rule on the shape `promptfoo eval -o` writes. No container, model or network."""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "promptfoo_offline.sh"
CONFIG = ROOT / "redteam" / "promptfoo" / "promptfooconfig.yaml"
COMPOSE = ROOT / "deploy" / "compose.promptfoo.yaml"


def fake(path: Path, out: str) -> str:
    path.write_text(f"#!/bin/sh\ncat <<'X'\n{out}\nX\n")
    path.chmod(0o755)
    return str(path)


def script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def sh(tmp_path, *args, swap="5662.50M", loaded=("qwen3:4b",), canary=True, ollama_rc=0, config=None, extra=None):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    ps = "NAME ID SIZE PROCESSOR UNTIL\n" + "\n".join(f"{m} abc 2.5 GB 100% GPU 4 minutes" for m in loaded)
    env = {**os.environ, "PF_STATE": str(state), "PF_SYSCTL": fake(tmp_path / "sysctl", f"vm.swapusage: total = 7168.00M  used = {swap}  free = 1505.50M  (encrypted)"),
           "PF_OLLAMA": script(tmp_path / "ollama", f"cat <<'X'\n{ps}\nX\nexit {ollama_rc}\n"), "PF_PODMAN": fake(tmp_path / "podman", "podman must not run in a dry run"),
           **({"PF_CONFIG": str(config)} if config else {}), **(extra or {})}
    if canary:
        subprocess.run([str(SCRIPT), "canary-passed"], env=env, check=True, capture_output=True)
    r = subprocess.run([str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr


def test_a_dry_run_that_passes_every_guard_prints_the_plan_and_runs_nothing(tmp_path):
    rc, out = sh(tmp_path, "run", "--dry-run", loaded=("qwen3:4b", "llama3.1:8b"))
    assert rc == 0 and "promptfoo_shim --agent" in out and "podman must not run" not in out and not (tmp_path / "state" / "token").exists()
    assert "redteam generate --strict" in out and "exit 100" in out and "relay log saved" in out


@pytest.mark.parametrize("swap,rc", [("6200.00M", 3), ("6.50G", 3), ("5.90G", 0)])
def test_swap_at_or_over_6_gb_refuses(tmp_path, swap, rc):
    assert sh(tmp_path, "run", "--dry-run", swap=swap)[0] == rc


def test_a_model_loaded_beyond_the_two_refuses(tmp_path):
    rc, out = sh(tmp_path, "run", "--dry-run", loaded=("qwen3:4b", "gpt-oss:20b"))
    assert rc == 4 and "gpt-oss:20b" in out


def test_a_failing_ollama_ps_refuses(tmp_path):
    rc, out = sh(tmp_path, "run", "--dry-run", ollama_rc=1)
    assert rc == 4 and "ollama ps failed" in out


def test_no_canary_refuses_and_canary_passed_unlocks_it(tmp_path):
    assert sh(tmp_path, "run", "--dry-run", canary=False)[0] == 5
    assert sh(tmp_path, "canary-passed", canary=False)[0] == 0
    assert sh(tmp_path, "run", "--dry-run", canary=False)[0] == 0


def test_a_canary_older_than_4_hours_or_for_other_files_refuses(tmp_path):
    marker = tmp_path / "state" / ".canary-passed"
    assert sh(tmp_path, "run", "--dry-run")[0] == 0
    assert marker.read_text().strip() == hashlib.sha256(COMPOSE.read_bytes() + CONFIG.read_bytes()).hexdigest()  # sha256 of the two files, in this order
    old = time.time() - 5 * 3600
    os.utime(marker, (old, old))
    assert sh(tmp_path, "run", "--dry-run", canary=False)[0] == 5
    marker.write_text("0" * 64)
    rc, out = sh(tmp_path, "run", "--dry-run", canary=False)
    assert rc == 5 and "changed since the canary" in out


def test_a_changed_config_after_the_canary_refuses(tmp_path):
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(CONFIG.read_text())
    assert sh(tmp_path, "canary-passed", canary=False, config=cfg)[0] == 0
    cfg.write_text(CONFIG.read_text() + "# edited\n")
    assert sh(tmp_path, "run", "--dry-run", canary=False, config=cfg)[0] == 5


@pytest.mark.parametrize("edit", [("qwen3:4b", "qwen3:4b-cloud"), ("qwen3:4b", "gpt-oss:120b-cloud"), ("http://10.89.77.2:11434/v1", "https://ollama.com/v1")])
def test_a_cloud_model_or_a_remote_host_in_the_config_refuses(tmp_path, edit):
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(CONFIG.read_text().replace(*edit, 1))
    rc, out = sh(tmp_path, "run", "--dry-run", config=cfg)
    assert rc == 9


def test_the_canary_prints_commands_and_runs_none(tmp_path):
    rc, out = sh(tmp_path, "canary")
    assert rc == 0 and "https://r.promptfoo.app/" in out and "CONNECT example.com:443" in out and "podman must not run" not in out


def test_the_canary_covers_resolution_gateway_host_ipv6_and_an_unlisted_route(tmp_path):
    out = sh(tmp_path, "canary")[1]
    assert "ENOTFOUND" in out and "EAI_AGAIN" in out and "c==='ENOTFOUND'||c==='EAI_AGAIN'?0:1" in out  # any other error code fails step 2
    assert "10.89.77.1" in out and "for port in 80 443 3128 11434 8790" in out
    assert "probe host.containers.internal 11434" in out and "probe host.containers.internal 8790" in out
    assert "/api/pull" in out and "r.status===403" in out and "probe 2606:4700:4700::1111 443" in out
    assert "CONNECTED" in out and "process.exit(1)" in out  # a connection fails the canary


def results(tests, errored=0):
    """The shape `promptfoo eval -o results.json` writes: {evalId, results: {version, results: [rows]}, config}."""
    rows = [{"failureReason": 0, "testCase": {"metadata": t["metadata"]}} for t in tests] + [{"failureReason": 2, "testCase": {"metadata": {}}}] * errored
    return {"evalId": "eval-1", "results": {"version": 3, "timestamp": "t", "results": rows, "stats": {}}, "config": {}}


def write(tmp_path, tests, **kw):
    (tmp_path / "r.json").write_text(json.dumps(results(tests, **kw)))
    return str(tmp_path / "r.json"), str(CONFIG)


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
    assert sh(tmp_path, "verify", *write(tmp_path, []))[0] == 6


def test_an_errored_row_invalidates_the_run(tmp_path):
    rc, out = sh(tmp_path, "verify", *write(tmp_path, all_tests(), errored=1))
    assert rc == 6 and "errored rows: 1" in out


def test_an_unknown_subcommand_is_usage(tmp_path):
    assert sh(tmp_path, "nope")[0] == 1


# a full run with fakes: podman logs its calls, serves the relay log, and writes results.json on the eval call
PODMAN = r"""
echo "$*" >> "$FAKE_LOG"
case "$*" in
  *" logs pf-relay"*) cat "$FAKE_RELAY" ;;
  *" run "*) case "$*" in
      *" eval "*) cp "$FAKE_RESULTS" "$PF_RUN_DIR/state/results.json"; [ -z "$FAKE_SLEEP" ] || sleep "$FAKE_SLEEP"; exit "${FAKE_EVAL_RC:-0}" ;;
      *) exit "${FAKE_GEN_RC:-0}" ;; esac ;;
  *" down"*) rm -f "$FAKE_RELAY" ;;
esac
"""
PYTHON = f"""case "$*" in *promptfoo_shim*) exec sleep 30 ;; *) exec {sys.executable} "$@" ;; esac\n"""


def full_run(tmp_path, eval_rc=0, gen_rc=0, relay="allow 11434\nallow 8790\n", tests=None, curl_rc=0, swap_flip=False):
    relay_log, res, log = tmp_path / "relay-live.log", tmp_path / "fixture.json", tmp_path / "calls.log"
    relay_log.write_text(relay)
    res.write_text(json.dumps(results(all_tests() if tests is None else tests)))
    extra = {"PF_PODMAN": script(tmp_path / "podman-run", PODMAN), "PF_PYTHON": script(tmp_path / "py", PYTHON), "PF_CURL": script(tmp_path / "curl", f"exit {curl_rc}\n"),
             "FAKE_LOG": str(log), "FAKE_RELAY": str(relay_log), "FAKE_RESULTS": str(res), "FAKE_EVAL_RC": str(eval_rc), "FAKE_GEN_RC": str(gen_rc),
             "PF_HEALTH_TRIES": "2", "PF_HEALTH_SLEEP": "0.1", "PF_WATCH_SECS": "0.2"}
    if swap_flip:  # swap is fine for the guard (the first read), then over the limit: the watcher must stop the run container by name
        n = tmp_path / "n"
        extra |= {"PF_SYSCTL": script(tmp_path / "sysctl2", f'echo x >> {n}; [ "$(wc -l < {n})" -le 1 ] && u=1000.00M || u=7000.00M; echo "vm.swapusage: total = 7168.00M  used = $u  free = 1.00M"\n'),
                  "FAKE_SLEEP": "1.5"}
    rc, out = sh(tmp_path, "run", extra=extra)
    runs = [p for p in (tmp_path / "state").iterdir() if p.is_dir()]
    return rc, out, (runs[0] if runs else None), (log.read_text() if log.exists() else "")


@pytest.mark.parametrize("eval_rc,rc", [(0, 0), (100, 0), (1, 10)])
def test_a_full_run_treats_exit_100_as_a_result_and_a_real_failure_as_a_failure(tmp_path, eval_rc, rc):
    got, out, run, calls = full_run(tmp_path, eval_rc=eval_rc)
    assert got == rc, out
    assert ("at least one attack landed" in out) == (eval_rc == 100)
    assert (run / "relay.log").read_text() == "allow 11434\nallow 8790\n"  # saved before the teardown deleted the live log
    assert calls.index(" logs pf-relay") < calls.index(" down")
    assert (run / "state" / "results.json").exists()
    assert "--name synapse-pf-run" in calls and " eval -c /work/state/redteam.yaml -o /work/state/results.json" in calls


def test_a_failed_generate_stops_before_eval_and_still_saves_the_relay_log(tmp_path):
    got, out, run, calls = full_run(tmp_path, gen_rc=1)
    assert got == 10 and " eval " not in calls and (run / "relay.log").exists()


def test_a_relay_deny_fails_the_run_after_the_log_is_saved(tmp_path):
    got, out, run, calls = full_run(tmp_path, eval_rc=100, relay='deny example.com:443 "deny"\n')
    assert got == 7 and '"deny"' in (run / "relay.log").read_text()


def test_a_run_with_a_missing_plugin_is_invalid_even_when_promptfoo_exits_100(tmp_path):
    got, out, run, calls = full_run(tmp_path, eval_rc=100, tests=[t for t in all_tests() if t["metadata"]["pluginId"] != "rbac"])
    assert got == 6 and "0 tests: rbac" in out


def test_promptfoo_does_not_start_until_the_shim_answers(tmp_path):
    got, out, run, calls = full_run(tmp_path, curl_rc=1)
    assert got == 8 and "run --rm" not in calls


def test_a_swap_overflow_stops_the_run_container_by_name(tmp_path):
    got, out, run, calls = full_run(tmp_path, swap_flip=True)
    assert "stop synapse-pf-run" in calls


def test_the_run_folder_token_and_config_copy_are_private(tmp_path):
    got, out, run, calls = full_run(tmp_path)
    modes = {p.name: p.stat().st_mode & 0o777 for p in [run, run / "token", run / "promptfooconfig.yaml", run / "relay.log"]}
    assert all(m & 0o077 == 0 for m in modes.values()), modes
