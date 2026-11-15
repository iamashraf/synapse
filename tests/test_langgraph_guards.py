"""LangGraph runs with tracing off: no langsmith pytest plugin, no import of langsmith by langchain-core, no socket
opened by a compile and run, no forbidden package installed, and the pins match the hashed lock."""
import asyncio
import importlib.metadata as md
import re
import socket
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from flow_fixtures import mutate
from synapse.flow import store

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ("langchain", "langchain-anthropic", "langgraph-cli", "langgraph-api", "langgraph-runtime-inmem",
             "langgraph-studio")


def test_langsmith_pytest_plugin_not_loaded(pytestconfig):
    loaded = [(name, getattr(plugin, "__name__", "")) for name, plugin in pytestconfig.pluginmanager.list_name_plugin()
              if plugin is not None]  # `-p no:x` leaves the name registered with None: blocked, not loaded
    assert [x for x in loaded if "langsmith" in x[0] or "langsmith" in x[1]] == []


def test_langchain_core_imports_without_langsmith():
    pytest.importorskip("langchain_core")
    code = "import sys, langchain_core.runnables, langchain_core.messages; assert 'langsmith' not in sys.modules"
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-400:]


def test_tracing_is_off(monkeypatch):
    pytest.importorskip("langsmith")
    from langsmith.utils import tracing_is_enabled
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
        monkeypatch.delenv(name, raising=False)
    assert tracing_is_enabled() is False


def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("a network connection was attempted")
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, refuse)
    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, refuse)


def _run_to_end(doc, enter_log):
    from langgraph.types import Command
    from synapse.workers.flow_graph import build

    async def effects(step_id, state):
        enter_log.append(step_id)
        return "ok" if doc.steps[step_id].type == "action" else None

    async def go():
        graph = build(doc, effects)
        cfg = {"configurable": {"thread_id": "t"}}
        out = await graph.ainvoke({"step": doc.start, "event": None, "seq": 0}, cfg)
        while "__interrupt__" in out:
            step = enter_log[-1]
            on = doc.steps[step].on
            event = "timeout" if "timeout" in on else next(iter(on))  # timeout ends the lost-card flow
            out = await graph.ainvoke(Command(resume=event), cfg)
        return out

    return asyncio.run(go())


@pytest.mark.parametrize("env_set", ["unset", "false"])
def test_compile_and_run_open_no_connection(monkeypatch, env_set):
    pytest.importorskip("langgraph")
    if env_set == "unset":
        monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    else:
        monkeypatch.setenv("LANGSMITH_TRACING", "false")
    _no_network(monkeypatch)
    lost_card = store.read("lost_card_line", "v001", ROOT / "flows")
    log: list[str] = []
    _run_to_end(lost_card, log)
    assert log[0] == lost_card.start and log[-1] == "bye"
    two_step = mutate(lambda d: d["steps"].update(front={"type": "action", "action": "check_verification",
                                                         "timeout_s": 5, "on": {"ok": "bye"}}))
    log = []
    _run_to_end(two_step, log)
    assert log == ["front", "bye"]


def test_no_forbidden_distribution_installed():
    installed = {d.metadata["Name"].lower().replace("_", "-") for d in md.distributions()}
    assert installed.isdisjoint(FORBIDDEN)


def test_lock_matches_pins_and_every_package_has_hashes():
    group = tomllib.loads((ROOT / "pyproject.toml").read_text())["dependency-groups"]["langgraph"]
    pins = dict(re.fullmatch(r"([A-Za-z0-9_.-]+)==(\S+)", g).groups() for g in group if "==" in g)
    lock = (ROOT / "deploy/requirements-langgraph.lock").read_text()
    entries = re.split(r"(?m)^(?=[A-Za-z0-9_.-]+==)", lock)[1:]
    locked = {}
    for e in entries:
        name, version = re.match(r"([A-Za-z0-9_.-]+)==(\S+)", e).groups()
        assert "--hash=sha256:" in e, name
        locked[name.lower().replace("_", "-")] = version
    assert pins and all(locked.get(n.lower().replace("_", "-")) == v for n, v in pins.items())


def test_setup_syncs_the_langgraph_group_into_the_main_venv():
    line = next(x for x in (ROOT / "scripts/setup.sh").read_text().splitlines()
                if x.startswith("uv sync --locked") and ".venv-stt" not in x and "--project" not in x)
    assert "--group pki" in line and "--group langgraph" in line
