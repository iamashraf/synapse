"""N calls in one process, each taking a no-tool turn at the same moment: our own time on a turn, the loop's lateness,
CPU seconds per turn and memory per call, as N grows (1, 5, 10, 25, 50; SYNAPSE_LOAD_N overrides).

The worker runs one job process per call, so production never puts N calls on one loop. What this gives the capacity
model is the per-turn CPU cost of our code (agents, hooks, guard, clause release, and the in-process call-state that
answers them, so an upper bound for the agent's share) and the point where one core saturates: our time stays flat
while the loop keeps up, and climbs once N turns' CPU exceeds the fakes' delays. Fakes and delays are test_turn_perf's.

The loop is a plain one: the harness's clock stands still while a call-state request runs on a thread, and with N
calls one is nearly always running, which would stretch every fake delay. Swap above 4096 MB used stops the ramp
(SYNAPSE_LOAD_SMOKE=1 runs N=1 regardless, to check the code). Marked `timing`: run with
`SYNAPSE_PERF_OUT=/tmp/calls.json pytest -m timing tests/test_load_calls.py`."""
import asyncio
import json
import os
import subprocess
import time

import psutil
import pytest
from fake_llm import say
from session_harness import FakeDispatcher, _SkippingLoop, lost_card_harness, main_line_flows
from seeded import snapshot as seeded_snapshot
from test_turn_perf import CRITICAL, REPLY, SLOW, TTFB, TTFT, Scripted, _probe, summary, turn_stamps, voice

from synapse.callstate.app import create_app

pytestmark = [pytest.mark.timing, pytest.mark.slow]

SMOKE = os.environ.get("SYNAPSE_LOAD_SMOKE") == "1"
NS = [1] if SMOKE else [int(n) for n in os.environ.get("SYNAPSE_LOAD_N", "1,5,10,25,50").split(",")]
SWAP_MAX_MB = 4096  # owner's rule: a ramp stops past this much swap in use
WARM, ROUNDS = 2, 5
TURN_WAIT = 120  # seconds a round of N turns may take before the run counts as stuck


class _PlainLoop(_SkippingLoop):
    def time(self):
        return asyncio.SelectorEventLoop.time(self)


def swap_used_mb() -> float:
    out = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, check=True).stdout
    return float(out.split("used = ")[1].split("M")[0])


def run_n(tmp_path, n: int) -> dict:
    proc = psutil.Process()
    runner = asyncio.Runner(loop_factory=_PlainLoop)
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), hop_limit=6,
                     flows_root=main_line_flows(), studio_snapshot=seeded_snapshot())
    rss0 = proc.memory_info().rss
    calls = []
    try:
        for i in range(n):
            (tmp_path / str(i)).mkdir()
            calls.append(lost_card_harness(tmp_path / str(i), llm=Scripted({"hello": say("hello", REPLY)}), tts=voice(),
                                           delay=SLOW, runner=runner, app=app))
        rss_started = proc.memory_info().rss

        async def all_turn():
            return await asyncio.wait_for(asyncio.gather(*(turn_stamps(h, "hello", "Your card") for h in calls)), TURN_WAIT)
        for _ in range(WARM):  # the first turn starts each call's cards lookup; caches fill
            runner.run(all_turn())
        turns, stalls, cpu, wall = [], [], 0.0, 0.0

        async def measured():
            probe = asyncio.create_task(_probe(stalls))
            await asyncio.sleep(0)
            try:
                return await all_turn()
            finally:
                probe.cancel()
        for _ in range(ROUNDS):
            c, w = time.process_time(), time.perf_counter()
            turns += runner.run(measured())
            cpu, wall = cpu + time.process_time() - c, wall + time.perf_counter() - w
        rss_end = proc.memory_info().rss
    finally:
        for h in calls:
            h.close()
        runner.close()
    critical = CRITICAL["no_tool"]
    return {"n": n, "turns": len(turns), "swap_mb": swap_used_mb(),
            "stages": {"to_first_request": summary([t["requests"][0] - SLOW["get_record"] for t in turns]),
                       "first_token_to_tts_text": summary([t["tts_text"] - t["requests"][-1] - TTFT for t in turns]),
                       "end_to_end_first_frame": summary([t["first_frame"] - critical - TTFB for t in turns])},
            "loop_lag": summary(stalls),
            "cpu_ms_per_turn": round(cpu / len(turns) * 1000, 2),
            "cpu_share_of_one_core": round(cpu / wall, 3),
            "rss_mb_per_call_started": round((rss_started - rss0) / n / 2**20, 2),
            "rss_mb_growth_per_call_after_turns": round((rss_end - rss_started) / n / 2**20, 2)}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "3.0")  # a filler would be a slow turn's first speech; not under test
    for name in ("MAX_CALLS_PER_CLIENT", "CALL_RATE_LIMIT", "MAX_CONCURRENT_CALLS", "MAX_CALLS_PER_PEER"):
        monkeypatch.setenv(name, "1000")


def test_turns_of_n_calls_at_once(tmp_path, monkeypatch):
    out = {"unit": "ms of our own time (wall time less the fakes' delays on the path), per turn; one process, one loop",
           "injected_s": {"ttft": TTFT, "tts_ttfb": TTFB, **SLOW}, "smoke": SMOKE, "runs": {}}
    try:
        for n in NS:
            if not SMOKE and (swap := swap_used_mb()) > SWAP_MAX_MB:
                out["runs"][str(n)] = {"skipped": f"swap {swap:.0f} MB used > {SWAP_MAX_MB}"}
                break
            monkeypatch.setenv("STATE_DB", str(tmp_path / f"state-{n}.db"))  # a fresh call-state store for each N
            (tmp_path / f"n{n}").mkdir()
            out["runs"][str(n)] = got = run_n(tmp_path / f"n{n}", n)
            assert got["turns"] == n * ROUNDS
    finally:
        if path := os.environ.get("SYNAPSE_PERF_OUT"):
            with open(path, "w") as f:
                json.dump(out, f, indent=1)
