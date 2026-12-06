"""The observers add no hop to the reply path: the agent worker never imports, calls or waits on the control service, and
no call-state route the worker uses reads an observer verdict or signal. Hard blocking (the worker's input screen, the step
gate, tier and cap checks) stays inline and model-free; model scoring stays in the observer service."""
import ast
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "synapse" / "workers"
CALLSTATE = ROOT / "synapse" / "callstate"


def test_the_worker_process_never_loads_the_control_service():
    """The worker's entry module and everything it imports, in a fresh interpreter."""
    code = ("import sys, synapse.workers.agent, synapse.workers.chat_inbound, synapse.workers.flow_langgraph; "
            "print(sorted(m for m in sys.modules if m.startswith('synapse.control')))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120,
                         env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)})
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "[]"


def test_no_worker_module_names_the_control_service_or_its_routes():
    for path in WORKER.rglob("*.py"):
        text = path.read_text()
        tree = ast.parse(text)
        mods = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)] + \
               [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        assert not [m for m in mods if m.startswith("synapse.control")], path
        for needle in ("http://observer", "https://observer", "OBSERVER_URL", "CONTROL_URL", "/verdict", "/interventions",
                       "/signals", "/coverage", "post-call-review"):
            assert needle not in text, (path, needle)


def test_only_the_observer_routes_and_the_wall_read_observer_rows_in_call_state():
    """A verdict is written and shown, never read by an action route; a signal is read only for the wall alert, the
    intervention evidence check and Explain."""
    readers = {p.name for p in CALLSTATE.glob("*.py") if "call.verdict" in p.read_text()}
    assert readers == {"intervention_routes.py"}
    readers = {p.name for p in CALLSTATE.glob("*.py") if "call.signal" in p.read_text()}
    assert readers <= {"signals.py", "store.py", "intervention_routes.py", "staff_monitor.py"}
    readers = {p.name for p in CALLSTATE.glob("*.py") if "observer_coverage" in p.read_text() or "observer_reviews" in p.read_text()}
    assert readers == {"observer_routes.py"}


def test_the_worker_has_no_route_or_dependency_to_the_observer_in_compose():
    services = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["services"]
    agent = services["agent"]
    assert "observer" not in str(agent.get("depends_on", {})) and "observer" not in str(agent.get("environment", {}))
    assert not any("observer" in str(s.get("depends_on", {})) for name, s in services.items() if name != "observer")
    assert "ports" not in services["observer"]  # it listens on nothing: it only reads the feed and posts to call-state
