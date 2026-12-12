"""The [budgets] config and the charge path in BoundSDK.create (risk-containment T6)."""
import asyncio
import logging
from types import SimpleNamespace

import anthropic
import pytest

from synapse import usage, usage_store
from synapse.evals.client import BudgetExceeded
from synapse.providers.config import Budget, ProvidersConfig, load_config
from synapse.providers.factory import make_async_sdk, make_sdk
from synapse.usage_store import Ledger, StoreUnreadable, UsageStore


def reply(inp=100, out=20):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text="hi")],
                           usage=SimpleNamespace(input_tokens=inp, output_tokens=out, cache_read_input_tokens=0, cache_creation_input_tokens=0))


@pytest.fixture
def sent(monkeypatch):
    """Both SDK classes replaced by one that records each request and answers `answer[0]` (a reply or an exception)."""
    class Calls(list):
        pass
    calls, answer = Calls(), [reply()]
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(var, raising=False)

    def result():
        if isinstance(answer[0], BaseException):
            raise answer[0]
        return answer[0]

    async def acreate(**kw):
        calls.append(kw)
        return result()

    def create(**kw):
        calls.append(kw)
        return result()
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=acreate)))
    calls.answer = answer
    return calls


@pytest.fixture
def budgets():
    return load_config().budgets


def ledger(tmp_path, budgets, enforce="on"):
    led = Ledger(str(tmp_path / "u.db"), budgets, enforce)
    usage_store.set_ledger(led)
    return led


def spent(led, key):
    return led.store().status([key])[key][:2]


def test_the_shipped_config_declares_the_three_budgets(budgets):
    assert {k: (b.mode, b.cap_usd, b.period) for k, b in budgets.items()} == {
        "dev_cloud": ("sandbox", 20.0, "lifetime"), "assistant": (None, 20.0, "lifetime"), "observer_day": ("live", 2.0, "day")}


def test_a_budget_selects_by_mode_role_and_cloud(budgets):
    dev, asst, obs = budgets["dev_cloud"], budgets["assistant"], budgets["observer_day"]
    assert dev.matches("sandbox", "eval.judge", True) and not dev.matches("live", "voice", True)
    assert not dev.matches("sandbox", "eval.judge", False)  # a local model costs nothing and is never capped
    assert asst.matches("sandbox", "builder", True) and not asst.matches("sandbox", "optimiser", True)
    assert obs.matches("live", "observer.sentiment", True) and obs.matches("live", "supervisor", True)
    assert not obs.matches("live", "voice", True) and not obs.matches("sandbox", "observer", True)


def test_the_config_refuses_an_unknown_role_a_zero_cap_and_an_extra_field():
    base = {"default": "a", "providers": {"a": {"kind": "openai-compatible", "model": "m", "base_url": "http://localhost:1/v1"}}}
    ok = ProvidersConfig.model_validate({**base, "budgets": {"x": {"cap_usd": 1, "roles": ["builder"]}}})
    assert ok.budgets["x"] == Budget(cap_usd=1, roles=["builder"])
    for bad in ({"cap_usd": 1, "roles": ["nope"]}, {"cap_usd": 0}, {"cap_usd": 1, "mood": "x"}):
        with pytest.raises(Exception):
            ProvidersConfig.model_validate({**base, "budgets": {"x": bad}})


def test_a_paid_sandbox_request_reserves_before_sending_and_settles_the_real_cost(sent, tmp_path, budgets):
    led = ledger(tmp_path, budgets)
    sent.answer[0] = reply(1000, 100)
    sdk = make_sdk("builder")
    sdk.messages.create(max_tokens=50, messages=[{"role": "user", "content": "x" * 400}])
    micro = round(1000 * 0.10 + 100 * 0.50)  # claude-haiku-5-5
    assert spent(led, "dev_cloud") == (micro, 0) and spent(led, "assistant") == (micro, 0) and spent(led, "observer_day") == (0, 0)


def test_the_request_is_refused_before_anything_is_sent_when_the_estimate_does_not_fit(sent, tmp_path, budgets):
    led = ledger(tmp_path, budgets)
    led.store().charge(["dev_cloud"], 20_000_000 - 1)
    with pytest.raises(BudgetExceeded):
        make_sdk("eval.judge").messages.create(max_tokens=1000, messages=[])
    assert sent == [] and spent(led, "dev_cloud") == (20_000_000 - 1, 0)


def test_an_error_releases_the_hold_and_a_timeout_settles_at_the_estimate(sent, tmp_path, budgets):
    led = ledger(tmp_path, budgets)
    sent.answer[0] = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        make_sdk("builder").messages.create(max_tokens=100, messages=[])
    assert spent(led, "dev_cloud") == (0, 0)
    sent.answer[0] = TimeoutError()
    with pytest.raises(TimeoutError):
        make_sdk("builder").messages.create(max_tokens=100, messages=[])
    est = usage_store.estimate({"max_tokens": 100, "messages": []}, "claude-haiku-5-5")[2]
    assert est > 0 and spent(led, "dev_cloud") == (est, 0)


def test_an_async_timeout_is_settled_at_the_estimate_and_recorded_as_estimated(sent, tmp_path, budgets, monkeypatch):
    led = ledger(tmp_path, budgets)
    got = []
    monkeypatch.setattr(usage, "_SINKS", [got.append])
    sent.answer[0] = asyncio.TimeoutError()
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(make_async_sdk("builder").messages.create(max_tokens=100, messages=[]))
    est = usage_store.estimate({"max_tokens": 100, "messages": []}, "claude-haiku-5-5")
    assert spent(led, "dev_cloud") == (est[2], 0)
    (e,) = got
    assert (e.outcome, e.input, e.output) == ("estimated", est[0], est[1])


def test_a_reply_without_usage_counts_at_the_estimate(sent, tmp_path, budgets):
    led = ledger(tmp_path, budgets)
    sent.answer[0] = SimpleNamespace(content=[], usage=None)
    make_sdk("builder").messages.create(max_tokens=100, messages=[])
    assert spent(led, "dev_cloud")[0] == usage_store.estimate({"max_tokens": 100, "messages": []}, "claude-haiku-5-5")[2]


def test_an_unreadable_or_missing_ledger_refuses_a_paid_sandbox_request(sent, tmp_path, budgets):
    bad = tmp_path / "bad.db"
    bad.write_text("not a database" * 200)
    for led in (Ledger(str(bad), budgets, "on"), Ledger(None, budgets, "on")):
        usage_store.set_ledger(led)
        with pytest.raises(StoreUnreadable):
            make_sdk("builder").messages.create(max_tokens=10, messages=[])
    assert sent == []


def test_an_unpriced_cloud_model_is_refused(sent, tmp_path, budgets, monkeypatch):
    ledger(tmp_path, budgets)
    sdk = make_sdk("builder")
    sdk.resolved = sdk.resolved.__class__(**{**vars(sdk.resolved), "model": "claude-unpriced-9"})
    with pytest.raises(BudgetExceeded, match="unpriced"):
        sdk.messages.create(max_tokens=10, messages=[])
    assert sent == []


def test_shadow_sends_and_logs_what_it_would_refuse_and_still_books_the_spend(sent, tmp_path, budgets, caplog):
    led = ledger(tmp_path, budgets, "shadow")
    led.store().charge(["dev_cloud"], 20_000_000)
    with caplog.at_level(logging.WARNING, logger="synapse.usage_store"):
        make_sdk("builder").messages.create(max_tokens=100, messages=[])
    assert len(sent) == 1
    assert spent(led, "dev_cloud")[0] > 20_000_000
    assert any("would refuse" in r.message for r in caplog.records)


def test_off_checks_nothing_and_a_store_that_cannot_be_read_does_not_matter(sent, tmp_path, budgets):
    usage_store.set_ledger(Ledger(None, budgets, "off"))
    make_sdk("builder").messages.create(max_tokens=10, messages=[])
    assert len(sent) == 1


def test_a_local_entry_is_never_capped(sent, tmp_path, budgets, monkeypatch):
    led = ledger(tmp_path, budgets)
    sdk = make_sdk("builder")
    sdk.resolved = sdk.resolved.__class__(**{**vars(sdk.resolved), "data_leaves_machine": False})
    sdk.messages.create(max_tokens=10, messages=[])
    assert len(sent) == 1 and spent(led, "dev_cloud") == (0, 0)


def test_a_live_observer_is_refused_once_the_day_is_spent_and_a_voice_turn_never_is(sent, tmp_path, budgets, monkeypatch):
    monkeypatch.setattr(usage, "_PROCESS", usage.UsageScope(usage.ExecMode.LIVE, "control"))
    led = ledger(tmp_path, budgets)
    asyncio.run(make_async_sdk("observer", agent="sentiment").messages.create(max_tokens=100, messages=[]))
    led.flush()
    UsageStore(led.path).charge(["observer_day"], 2_000_000)
    led.refresh_live()
    with pytest.raises(BudgetExceeded):
        asyncio.run(make_async_sdk("observer", agent="sentiment").messages.create(max_tokens=100, messages=[]))
    asyncio.run(make_async_sdk("summariser").messages.create(max_tokens=100, messages=[]))  # no budget covers it


def test_the_shipped_default_is_on_and_a_first_run_ledger_seeds_its_budgets_and_refuses_nothing_at_start(sent, tmp_path, monkeypatch):
    monkeypatch.delenv("SPEND_ENFORCE", raising=False)
    monkeypatch.setenv("USAGE_DB", str(tmp_path / "first.db"))
    led = usage_store.ledger()
    assert led.enforce == "on"
    sdk = make_sdk("builder")
    sdk.messages.create(max_tokens=50, messages=[{"role": "user", "content": "hi"}])
    assert len(sent) == 1 and set(load_config().budgets) <= set(led.store().status(list(load_config().budgets)))


def test_a_value_other_than_on_shadow_off_fails_closed(monkeypatch):
    monkeypatch.setenv("SPEND_ENFORCE", "nonsense")
    assert usage_store.ledger().enforce == "on"
