"""Offline tests for the first-token measurement: plan, cap, timing, errors, summary, file. No live request: clients are
fakes or a loopback server; the login client is never built."""
import asyncio
import importlib.util
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from test_provider_first_token import SETTINGS, FakeAnthropic, reg  # noqa: F401

from synapse.evals import ttft

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = {"front_door": "sys-fd", "lost_card": "sys-lc"}
TOOLS = {"front_door": [{"name": "t"}], "lost_card": [{"name": "t"}]}
USAGE = NS(input_tokens=100, output_tokens=10, cache_read_input_tokens=50, cache_creation_input_tokens=0)


def ev(kind, **kw):
    return NS(type=kind, **kw)


TEXT = [ev("message_start"), ev("content_block_delta", delta=NS(type="text_delta", text="SECRET-REPLY"))]
TOOL = [ev("message_start"), ev("content_block_start", content_block=NS(type="tool_use")),
        ev("content_block_delta", delta=NS(type="text_delta", text="x"))]


class FakeStream:
    def __init__(self, events, clock, times, usage=USAGE):
        self.events, self.clock, self.times, self.usage = events, clock, times, usage

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def __aiter__(self):
        for e, t in zip(self.events, self.times):
            self.clock.t = t
            yield e

    async def get_final_message(self):
        return NS(usage=self.usage)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


class FakeClient:
    """Takes from the counter like the request hook does; scripted outcomes: events or an exception per call."""

    def __init__(self, counter, clock, script):
        self.counter, self.clock, self.script, self.calls = counter, clock, list(script), 0

    def stream(self, **kw):
        self.counter.take()
        self.calls += 1
        out = self.script.pop(0) if self.script else TEXT
        if isinstance(out, Exception):
            raise out
        return FakeStream(out, self.clock, [10.0 + 0.5, 10.0 + 0.9, 10.0 + 1.2][: len(out)])


def run(plan, cap, script=None, sleeps=None):
    clock, counter = Clock(), ttft.Counter(cap)
    clock.t = 10.0  # request sent at t=10
    sleeps = [] if sleeps is None else sleeps

    async def sleep(s):
        sleeps.append(s)
    samples, stop = asyncio.run(ttft.run_plan(plan, lambda n, c: FakeClient(c, clock, script or []), counter,
                                              systems=SYSTEMS, tools=TOOLS, sleep=sleep, clock=clock, log=lambda *_: None))
    return samples, stop, counter, sleeps


class Err(Exception):
    def __init__(self, status=None, msg="boom"):
        super().__init__(msg)
        self.status_code = status


# --- pure parts -----------------------------------------------------------------------------------------------------

def test_percentile_is_nearest_rank():
    v = list(range(1, 11))
    assert ttft.pctl(v, 50) == 5 and ttft.pctl(v, 95) == 10 and ttft.pctl([3.0], 95) == 3.0 and ttft.pctl([], 50) is None


def test_plan_is_seeded_and_balanced():
    counts = {"baseline": 10, "think_off_low": 10, "effort_low": 10}
    a, b, c = ttft.make_plan(counts, 1), ttft.make_plan(counts, 1), ttft.make_plan(counts, 2)
    assert a == b and a != c and len(a) == 30
    for r in range(10):  # every variant once per round
        assert sorted(n for rr, n in a if rr == r) == sorted(counts)
    assert len({tuple(n for rr, n in a if rr == r) for r in range(10)}) > 1  # the order is shuffled per round


def test_uneven_counts_split_the_budget():
    plan = ttft.make_plan({"baseline": 10, "effort_low": 4}, 1)
    assert sum(n == "effort_low" for _, n in plan) == 4 and len(plan) == 14


def test_plan_above_cap_is_refused():
    ttft.check_plan([1] * 80, 80)
    with pytest.raises(ValueError, match="below the 81"):
        ttft.check_plan([1] * 81, 80)


def test_unknown_variant_refused():
    with pytest.raises(ValueError, match="unknown variant"):
        ttft.parse_variants("nope", 10)


def test_variants_build_the_right_role_settings():
    r = ttft.resolve(ttft.VARIANTS["baseline"])
    assert (r.thinking, r.effort, r.caching, r.retries) == ("default", None, False, 0)
    r = ttft.resolve(ttft.VARIANTS["effort_low"])
    assert (r.thinking, r.effort, r.caching) == ("default", "low", False)
    r = ttft.resolve(ttft.VARIANTS["think_off_low"])
    assert (r.thinking, r.effort, r.caching) == ("disabled", "low", False)
    r = ttft.resolve(ttft.VARIANTS["think_off_low_cache"])
    assert (r.thinking, r.effort, r.caching, r.model, r.kind) == ("disabled", "low", "static", "claude-haiku-5-5", "anthropic-login")
    assert ttft.VARIANTS["think_off_low_cache_lc"].agent == "lost_card"
    assert ttft.resolve(ttft.VARIANTS["baseline_cache"]).caching == "static" and ttft.resolve(ttft.VARIANTS["baseline_cache"]).effort is None


def test_default_set_fits_the_cap_with_spare():
    assert len(ttft.make_plan(ttft.parse_variants(None, 10))) == 60


# --- cap and errors -------------------------------------------------------------------------------------------------

def test_counter_never_exceeds_cap():
    c = ttft.Counter(3)
    for _ in range(3):
        c.take()
    with pytest.raises(ttft.CapReached):
        c.take()
    assert c.n == 3


def test_run_stops_cleanly_at_the_cap():
    plan = ttft.make_plan({"baseline": 10}, 1)
    samples, stop, counter, _ = run(plan, cap=4)
    assert counter.n == 4 and len(samples) == 4 and "cap 4" in stop


def test_transient_error_waits_60s_once_then_retries():
    plan = [(0, "baseline"), (1, "baseline")]
    samples, stop, counter, sleeps = run(plan, 80, script=[Err(503), TEXT])
    assert sleeps == [60.0] and stop is None and counter.n == 3  # the retry counted as a request
    assert samples[0]["error"] == "Err [status 503]" and "error" not in samples[1]


def test_transient_twice_stops_and_reports():
    samples, stop, counter, sleeps = run([(0, "baseline"), (1, "baseline")], 80, script=[Err(503), Err(503)])
    assert sleeps == [60.0] and counter.n == 2 and "transient error twice" in stop and len(samples) == 2


def test_credential_validation_failure_is_transient():
    assert ttft.transient(Err(None, "Credential validation failed")) and ttft.transient(TimeoutError())
    assert not ttft.transient(Err(400))


def test_other_error_is_a_failed_sample_and_the_run_goes_on():
    samples, stop, counter, sleeps = run([(0, "baseline"), (1, "baseline")], 80, script=[Err(400, "SECRET-BODY"), TEXT])
    assert sleeps == [] and stop is None and counter.n == 2
    assert samples[0]["error"] == "Err [status 400]" and "SECRET" not in json.dumps(samples)


# --- timing and summary ---------------------------------------------------------------------------------------------

def test_timings_come_from_the_scripted_stream():
    samples, _, _, _ = run([(0, "baseline")], 80, script=[TEXT])
    s = samples[0]
    assert s["ttft_event"] == pytest.approx(0.5) and s["ttft_text"] == pytest.approx(0.9)
    assert s["ttft_tool"] is None and s["ttft_first_token"] == pytest.approx(0.9)
    assert s["cold"] is True and s["text_chars"] == len("SECRET-REPLY") and s["cache_read_input_tokens"] == 50


def test_tool_first_token_is_the_minimum():
    s = run([(0, "baseline")], 80, script=[TOOL])[0][0]
    assert s["ttft_tool"] == pytest.approx(0.9) and s["ttft_text"] == pytest.approx(1.2) and s["ttft_first_token"] == pytest.approx(0.9)


def test_first_sample_of_each_client_is_cold():
    plan = [(0, "baseline"), (0, "effort_low"), (1, "baseline"), (1, "effort_low")]
    samples = run(plan, 80)[0]
    assert [(s["variant"], s["cold"]) for s in samples] == [("baseline", True), ("effort_low", True), ("baseline", False), ("effort_low", False)]


def test_summary_math():
    mk = lambda cold, ft, out=10, cr=0, cw=0: {"variant": "v", "cold": cold, "ttft_first_token": ft, "input_tokens": 1000,  # noqa: E731
                                                "output_tokens": out, "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}
    rows = [mk(True, 2.0, cw=100), mk(False, 0.4, cr=100), mk(False, 0.6, cr=100), mk(False, 0.8, cr=100), {"variant": "v", "cold": False, "error": "E"}]
    m = ttft.summarise(rows)["v"]
    assert (m["n"], m["errors"], m["requests"]) == (4, 1, 5)
    assert m["cold_median"] == 2.0 and m["warm_median"] == pytest.approx(0.6)
    assert m["p50"] == 0.6 and m["p95"] == 2.0  # nearest rank over [0.4, 0.6, 0.8, 2.0]
    assert m["cache_read_total"] == 300 and m["cache_creation_total"] == 100 and m["mean_output_tokens"] == 10
    assert m["est_cost_per_call_usd"] == pytest.approx((4 * 1000 * 0.10 + 300 * 0.01 + 100 * 0.125 + 40 * 0.50) / 4 / 1e6)
    assert "v " in ttft.table({"v": m})


def test_dry_run_plan_text_shows_the_budget_split():
    t = ttft.plan_text(ttft.parse_variants("baseline,effort_low=4", 10), 80, 1)
    assert "baseline" in t and "samples=4" in t and "planned requests 14 of cap 80" in t and "estimated cost" in t


# --- the file -------------------------------------------------------------------------------------------------------

def test_results_file_is_mode_600_dir_700_and_has_no_reply_text(tmp_path):
    samples = run([(0, "baseline")], 80)[0]
    p = ttft.write_results(tmp_path / "ttft", {"samples": samples, "summary": ttft.summarise(samples)})
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600 and stat.S_IMODE(os.stat(p.parent).st_mode) == 0o700
    assert "SECRET-REPLY" not in p.read_text() and json.loads(p.read_text())["samples"][0]["text_chars"] == 12


def test_results_file_is_never_overwritten(tmp_path):
    from datetime import datetime, timezone
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ttft.write_results(tmp_path, {}, now)
    with pytest.raises(FileExistsError):
        ttft.write_results(tmp_path, {}, now)


# --- the real client path against a loopback fake -------------------------------------------------------------------

def test_live_adapter_streams_to_loopback_with_settings_and_hook_counts(tmp_path):
    spec = importlib.util.spec_from_file_location("mft", ROOT / "scripts" / "measure_first_token.py")
    mft = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mft)
    fake = FakeAnthropic()
    try:
        v = ttft.VARIANTS["think_off_low_cache"]
        registry = reg(fake, tmp_path, ttft.role_binding(v).model_dump(exclude_unset=True))
        counter = ttft.Counter(2)
        client = mft._Live("think_off_low_cache", counter, registry=registry)
        sample = asyncio.run(ttft.run_sample(client, v, "hello", "sys text", [{"name": "t", "description": "d", "input_schema": {"type": "object"}}]))
        assert counter.n == 1 and len(fake.bodies) == 1  # the hook counted the one HTTP request
        b = fake.bodies[0]
        assert b["stream"] is True and b["max_tokens"] == 1024 and b["model"] == "claude-haiku-5-5"
        assert b["thinking"] == {"type": "disabled"} and b["output_config"] == {"effort": "low"}
        assert b["system"][-1]["cache_control"] == {"type": "ephemeral"} and b["tools"][-1]["cache_control"] == {"type": "ephemeral"}
        assert b["messages"] == [{"role": "user", "content": "hello"}]
        assert sample["ttft_text"] is not None and sample["ttft_first_token"] <= sample["total"] and sample["output_tokens"] == 1
        assert not hasattr(client._sdk._inner, "_retries_left") and client._sdk._inner.max_retries == 0
    finally:
        fake.close()


def test_the_login_client_is_not_built_by_dry_run(monkeypatch, capsys):
    import anthropic
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda *a, **k: pytest.fail("client built"))
    spec = importlib.util.spec_from_file_location("mft2", ROOT / "scripts" / "measure_first_token.py")
    mft = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mft)
    assert mft.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "planned requests 60 of cap 80" in out and "0 requests made" in out
    with pytest.raises(ValueError, match="below the 60"):
        mft.main(["--dry-run", "--cap", "59"])


def test_the_priced_model_is_the_voice_role_of_the_providers_file():
    from synapse.providers.config import load_config
    from synapse.providers.registry import Providers
    assert ttft.voice_model() == Providers(load_config()).resolve("voice").model and not hasattr(ttft, "MODEL")
