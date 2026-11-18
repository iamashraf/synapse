"""Offline timing: the first-use imports a call's first turn used to pay on the event loop. Libraries the worker already loaded are imported first, so only the marginal cost shows.
Run in a fresh interpreter per case: `python scripts/bench_first_turn_imports.py` prints ms for the cold import set (what prewarm now does at worker
start instead). Deterministic enough to compare before/after; no network, no models."""
import subprocess
import sys

CODE = "import livekit.agents, anthropic, synapse.workers.common;import time;t=time.perf_counter();{}\nprint(round((time.perf_counter()-t)*1000))"
CASES = {"httpcore+ssl": "import httpcore, ssl",
         "connector_tools (synapse.audit.*)": "from synapse.workers import connector_tools"}
for name, stmt in CASES.items():
    out = subprocess.run([sys.executable, "-c", CODE.format(stmt)], capture_output=True, text=True, timeout=120)
    print(f"{name}: {out.stdout.strip() or out.stderr.strip()[-200:]} ms")
