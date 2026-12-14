import importlib
import json
import logging
from types import SimpleNamespace

import pytest
from livekit.agents.metrics import LLMMetrics

import synapse.usage as usage_mod
from synapse.usage import PRICES, UsageLedger, log_usage_summary

P = PRICES["claude-haiku-5-5"]


def metrics(**kw):
    base = dict(label="x", request_id="r", timestamp=0, duration=1, ttft=.1, cancelled=False, completion_tokens=7,
                prompt_tokens=1000, prompt_cached_tokens=600, cache_creation_tokens=100, total_tokens=1007,
                tokens_per_second=1)
    return LLMMetrics(**{**base, **kw})


def test_cache_fields_missing_count_as_zero():
    u = UsageLedger()
    u.record_sdk("a", SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=None))
    assert u.agents()["a"].total_input == 10 and u.agents()["a"].cache_read == 0


def test_negative_or_none_counts_as_zero():
    u = UsageLedger()
    u.record("a", input=-5, cache_read=None, output=3)
    assert u.agents()["a"].total_input == 0 and u.agents()["a"].output == 3


def test_llm_metrics_split_the_plugin_sum():
    u = UsageLedger()
    u.record_llm_metrics("a", metrics())
    a = u.agents()["a"]
    assert (a.input, a.cache_read, a.cache_creation, a.output, a.total_input) == (300, 600, 100, 7, 1000)
    assert a.hit_rate == pytest.approx(0.6) and u.last_input("a") == 1000


def test_cancelled_preemptive_reply_still_counts():
    u = UsageLedger()
    u.record_llm_metrics("a", metrics(cancelled=True))
    a = u.agents()["a"]
    assert (a.requests, a.cancelled, a.total_input, a.output) == (1, 1, 1000, 7)


def test_empty_agent_hit_rate_is_zero_and_last_input_zero():
    u = UsageLedger()
    assert u.last_input("nobody") == 0 and u.total().hit_rate == 0.0


def test_total_is_sum_of_agents_and_peak_is_max():
    u = UsageLedger()
    u.record("a", input=100, output=1)
    u.record("a", input=50)
    u.record("b", input=300, cache_read=10, output=2)
    t = u.total()
    assert (t.requests, t.input, t.cache_read, t.output) == (3, 450, 10, 3)
    assert t.peak_input == max(u.agents()["a"].peak_input, u.agents()["b"].peak_input) == 310


def test_cost_uses_four_prices():
    u = UsageLedger()
    u.record("a", input=1_000_000, cache_read=1_000_000, cache_creation=1_000_000, output=1_000_000)
    assert u.cost_usd() == pytest.approx(P.input + P.cache_read + P.cache_write + P.output)
    assert u.cost_usd("a") == u.cost_usd()


def test_cache_read_is_cheaper_than_fresh_input():
    assert P.cache_read < P.input < P.cache_write


def test_only_the_two_runtime_models_are_priced():
    assert set(PRICES) == {"claude-haiku-5-5", "claude-sonnet-5-5"}
    assert (P.input, P.output) == (0.10, 0.50)
    S = PRICES["claude-sonnet-5-5"]
    assert (S.input, S.cache_read, S.cache_write, S.output) == (2.0, 0.20, 2.50, 10.0)


def test_unknown_model_fails_budget_closed():
    u = UsageLedger()
    u.record("a", input=1, model="claude-unknown")
    with pytest.raises(KeyError):
        u.cost_usd()
    s = log_usage_summary(u, "c1", None, logging.getLogger("t"), service="agent")
    assert s["cost_usd"] is None and s["exceeded"] is True
    assert s["agents"]["a"]["cost_usd"] is None


def test_unknown_model_in_one_agent_still_fails_total():
    u = UsageLedger()
    u.record("a", input=1)
    u.record("b", input=1, model="claude-unknown")
    assert u.cost_usd("a") > 0
    with pytest.raises(KeyError):
        u.cost_usd()


def test_summary_flags_over_budget():
    u = UsageLedger()
    u.record("a", input=1_000_000)
    assert u.summary(budget_usd=0.05)["exceeded"] is True
    assert u.summary(budget_usd=0.5)["exceeded"] is False
    assert u.summary()["budget_usd"] == usage_mod.CALL_COST_BUDGET_USD


def ledger_costing(usd: float) -> UsageLedger:
    u = UsageLedger()
    u.record("a", input=round(usd * 1_000_000 / P.input))
    return u


def test_the_call_budget_boundary_at_just_under_and_just_over(monkeypatch):
    """A call is over budget only past the budget: at it and under it is not, one token past it is."""
    monkeypatch.setattr(usage_mod, "CALL_COST_BUDGET_USD", 0.05)  # the default, whatever the environment says
    at = ledger_costing(0.05)
    assert at.over_budget(budget=at.cost_usd()) is False and at.over_budget(budget=at.cost_usd() - 1e-9) is True
    for cost, over in ((0.049, False), (0.051, True), (0.06, True), (0.09, True)):
        u = ledger_costing(cost)
        assert u.over_budget() is over and u.summary()["exceeded"] is over, cost


def test_an_unpriced_call_is_flagged_by_the_summary_but_not_handed_to_a_person():
    u = UsageLedger()
    u.record("a", model="no-such-model", input=10_000_000)
    assert u.over_budget() is False and u.summary()["exceeded"] is True


def test_summary_line_has_no_text(caplog):
    u = UsageLedger()
    u.record("a", input=10, output=2)
    u.count("compactions")
    with caplog.at_level(logging.INFO, logger="t"):
        log_usage_summary(u, "c1", {"x": 1}, logging.getLogger("t"), service="agent")
    d = json.loads(caplog.records[-1].getMessage())
    assert set(d) == {"event", "call_id", "service", "at", "agents", "total", "framework", "cost_usd", "budget_usd", "exceeded",
                      "counters"}
    assert set(d["agents"]["a"]) == {"requests", "input", "cache_read", "cache_creation", "output", "peak_input",
                                     "cancelled", "hit_rate", "cost_usd"}
    assert d["service"] == "agent" and d["event"] == "usage_summary" and d["counters"] == {"compactions": 1}


def test_default_budget(monkeypatch):
    monkeypatch.delenv("CALL_COST_BUDGET_USD", raising=False)
    assert importlib.reload(usage_mod).CALL_COST_BUDGET_USD == 0.05


@pytest.mark.parametrize("v", ["0", "-1", "abc", "nan", "inf"])
def test_bad_budget_env_rejected(monkeypatch, v):
    monkeypatch.setenv("CALL_COST_BUDGET_USD", v)
    with pytest.raises(ValueError):
        importlib.reload(usage_mod)
    monkeypatch.delenv("CALL_COST_BUDGET_USD")
    importlib.reload(usage_mod)


import asyncio  # noqa: E402
import json as _json  # noqa: E402

from synapse.control.observers import ObserverModel, Usage as ObsUsage  # noqa: E402
from synapse.control.supervisor import Conflict, ask_supervisor  # noqa: E402
from synapse.evals.client import ClaudeClient  # noqa: E402
from tests.fake_claude import AsyncFakeSDK, FakeSDK, text_reply, tool_reply  # noqa: E402

SECRET = "my-card-is-ZZSECRETZZ"


def test_a_supervisor_call_is_costed_under_its_own_role():
    led = UsageLedger()
    sdk = AsyncFakeSDK([tool_reply("SupervisorOut", {"action": "none", "reason": SECRET}, inp=1000, out=100)])
    asyncio.run(ask_supervisor(ObserverModel(sdk), Conflict(signals=(SECRET,)), "p", 3, led))
    s = led.summary()
    assert list(s["agents"]) == ["supervisor"] and s["agents"]["supervisor"]["input"] == 1000
    assert SECRET not in _json.dumps(s)


def test_a_judge_call_is_costed_under_the_judge_role_at_the_judges_price():
    c = ClaudeClient(100_000, FakeSDK([tool_reply("t", {}, inp=2000, out=10)]))
    c.create("case", max_tokens=16, messages=[{"role": "user", "content": SECRET}])
    row = c.ledger.summary()["agents"]["eval.judge"]
    assert row["input"] == 2000 and row["cost_usd"] is not None
    assert SECRET not in _json.dumps(c.ledger.summary())


def test_record_counts_takes_the_observers_usage():
    led = UsageLedger()
    led.record_counts("observer", ObsUsage(10, 5, 3, 2), "claude-haiku-5-5")
    a = led.agents()["observer"]
    assert (a.input, a.output, a.cache_read, a.cache_creation) == (10, 5, 3, 2)


def test_the_summariser_call_is_costed_under_its_own_role_without_the_transcript(monkeypatch):
    from types import SimpleNamespace as NS

    from synapse.workers import common

    sdk = AsyncFakeSDK([text_reply("They lost a card.", inp=500, out=40)])
    sdk.resolved = NS(model="claude-haiku-5-5", entry_name="e")
    monkeypatch.setattr(common, "make_async_sdk", lambda role: sdk)
    monkeypatch.setattr(common, "require_ok", lambda *a: None)

    class Mem:
        call_id = "c1"

        async def save(self, kind, text):
            pass
    session = NS(history=NS(messages=lambda: [NS(role="user", text_content=SECRET)]))
    led = UsageLedger()
    asyncio.run(common.save_call_memory(session, Mem(), ledger=led))
    s = led.summary()
    assert list(s["agents"]) == ["summariser"] and s["agents"]["summariser"]["output"] == 40
    assert SECRET not in _json.dumps(s)


def test_each_request_is_priced_by_the_model_the_metric_names_not_the_session_default():
    from livekit.agents.metrics.base import Metadata
    u = UsageLedger()
    u.record_llm_metrics("v", metrics(prompt_tokens=1_000_000, prompt_cached_tokens=0, cache_creation_tokens=0,
                                      completion_tokens=0, metadata=Metadata(model_name="claude-sonnet-5-5")),
                         "claude-haiku-5-5")
    assert u.cost_usd("v") == pytest.approx(2.0)
    u.record_llm_metrics("w", metrics(prompt_tokens=1_000_000, prompt_cached_tokens=0, cache_creation_tokens=0,
                                      completion_tokens=0), "claude-haiku-5-5")
    assert u.cost_usd("w") == pytest.approx(0.10)


def test_a_metric_naming_an_unpriced_model_is_unpriced_not_the_default():
    from livekit.agents.metrics.base import Metadata
    u = UsageLedger()
    u.record_llm_metrics("v", metrics(metadata=Metadata(model_name="some-other-model")), "claude-haiku-5-5")
    with pytest.raises(KeyError):
        u.cost_usd()


def test_summary_line_is_appended_to_the_usage_file_when_configured(tmp_path, monkeypatch):
    f = tmp_path / "usage.jsonl"
    u = UsageLedger()
    u.record("voice", input=10, output=2)
    monkeypatch.delenv("USAGE_SUMMARY_FILE", raising=False)
    log_usage_summary(u, "c1", None, logging.getLogger("t"), service="control")
    assert not f.exists()
    monkeypatch.setenv("USAGE_SUMMARY_FILE", str(f))
    log_usage_summary(u, "c1", None, logging.getLogger("t"), service="control")
    [line] = f.read_text().splitlines()
    d = json.loads(line)
    assert d["service"] == "control" and d["call_id"] == "c1" and d["at"].endswith("Z") and "voice" in d["agents"]



def test_usage_file_is_bounded_and_holds_no_text(tmp_path, monkeypatch):
    import synapse.usage as m
    f = tmp_path / "usage.jsonl"
    monkeypatch.setenv("USAGE_SUMMARY_FILE", str(f))
    monkeypatch.setattr(m, "USAGE_FILE_MAX_BYTES", 2000)
    u = UsageLedger()
    u.record("voice", input=10, output=2)
    for i in range(50):
        log_usage_summary(u, f"c{i}", None, logging.getLogger("t"), service="agent")
    assert f.stat().st_size <= 2000 + 2000 and (tmp_path / "usage.jsonl.1").exists()
    assert {p.name for p in tmp_path.iterdir()} == {"usage.jsonl", "usage.jsonl.1", "usage.jsonl.lock"}
    d = json.loads(f.read_text().splitlines()[-1])
    assert set(d) == {"event", "call_id", "service", "at", "agents", "total", "framework", "cost_usd", "budget_usd", "exceeded", "counters"}
    assert all(isinstance(v, (int, float, type(None), bool)) for a in d["agents"].values() for v in a.values())


def test_two_writers_rotating_at_once_lose_no_line(tmp_path, monkeypatch):
    import fcntl
    import os
    import threading
    f = tmp_path / "usage.jsonl"
    f.write_text("".join(f"old{i}".ljust(99) + "\n" for i in range(20)))
    monkeypatch.setenv("USAGE_SUMMARY_FILE", str(f))
    monkeypatch.setattr(usage_mod, "USAGE_FILE_MAX_BYTES", 1000)
    arrived = threading.Event()
    getsize, flock = os.path.getsize, fcntl.flock

    def size(p):
        n = getsize(p)
        if threading.current_thread().name == "one":
            assert arrived.wait(5)
        elif threading.current_thread().name == "two":
            arrived.set()
        return n

    def lock(fd, op):
        if threading.current_thread().name == "two" and op & fcntl.LOCK_EX:
            arrived.set()
        return flock(fd, op)
    monkeypatch.setattr(os.path, "getsize", size)
    monkeypatch.setattr(fcntl, "flock", lock)
    u = UsageLedger()
    one = threading.Thread(target=log_usage_summary, args=(u, "A", None, logging.getLogger("t")), kwargs={"service": "x"}, name="one")
    two = threading.Thread(target=log_usage_summary, args=(u, "B", None, logging.getLogger("t")), kwargs={"service": "x"}, name="two")
    one.start()
    two.start()
    one.join(10), two.join(10)
    lines = [ln for p in (f, tmp_path / "usage.jsonl.1") if p.exists() for ln in p.read_text().splitlines()]
    assert {f"old{i}" for i in range(20)} <= {ln.strip() for ln in lines}
    assert sorted(json.loads(ln)["call_id"] for ln in lines if ln.startswith("{")) == ["A", "B"]


def test_over_budget_only_on_a_priced_cost_past_the_budget(monkeypatch):
    u = UsageLedger()
    assert not u.over_budget(0.01)
    u.record("voice", input=1_000_000, model="claude-haiku-5-5")
    assert u.over_budget(0.01) and not u.over_budget(1000.0)
    u.record("voice", input=10, model="no-such-model")
    assert u.summary(0.01)["exceeded"] and not u.over_budget(0.01)  # unpriced: the summary flags it, enforcement does not


def test_a_providers_file_price_wins_over_the_built_in_table(monkeypatch, caplog):
    from synapse import usage
    monkeypatch.setattr(usage, "_CONFIGURED", {})
    new = usage.ModelPrice(input=9.0, cache_read=0.9, cache_write=11.0, output=40.0)
    caplog.set_level("WARNING", "synapse.usage")
    usage.register_price("claude-haiku-5-5", new)
    usage.register_price("claude-haiku-5-5", new)
    assert usage.price_of("claude-haiku-5-5") == new
    assert [r.getMessage().count("differs") for r in caplog.records] == [1]
    assert usage.price_of("claude-sonnet-5-5") == usage.PRICES["claude-sonnet-5-5"]
