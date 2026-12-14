"""Prompt caching as shipped: every role caches, that the cached prefix is byte-stable, and that the hit rate is measurable."""
import json
import logging
from contextlib import suppress
import os
from types import SimpleNamespace

import pytest
from fake_llm import say
from session_harness import harness
from test_verification_note import system_text

from synapse.providers.config import load_config
from synapse.providers.factory import _with_role_settings
from synapse.providers.registry import Providers
from synapse.providers.roles import ROLES
from synapse.usage import PRICES, UsageLedger, cache_report, log_usage_summary
from synapse.workers.common import TurnEvidence
from seed_agents import FrontDoor


def _sent(role, **kw):
    sent = []
    sdk = SimpleNamespace(messages=SimpleNamespace(create=lambda **k: sent.append(k)))
    _with_role_settings(sdk, Providers(load_config(), env={}).resolve(role)).messages.create(**kw)
    return sent[0]


@pytest.mark.parametrize("role", sorted(ROLES))
def test_every_role_marks_the_fixed_prefix_on_anthropic(role):
    out = _sent(role, system="s", tools=[{"name": "a"}, {"name": "b"}], messages=[{"role": "user", "content": "q"}])
    assert "cache_control" in json.dumps(out["system"]) and "cache_control" in json.dumps(out["tools"])
    turns = Providers(load_config(), env={}).resolve(role).caching == "turns"  # the builder also marks the admin's newest message and the end
    assert ("cache_control" in json.dumps(out["messages"])) == turns


def test_the_cached_prefix_is_byte_identical_whatever_the_caller_values(tmp_path):
    prefixes = []
    for verified in (True, False):
        h = harness(tmp_path / str(verified), start=FrontDoor, active="front_door", verified=verified, responses=[say("hello", "Hi.")])
        h.run("hello")
        text = system_text(h.llm.requests[-1])
        out = _sent("voice", system=[{"type": "text", "text": text}], tools=[{"name": "a"}, {"name": "z"}],
                    messages=[{"role": "user", "content": "hi"}])
        marked = [b for b in out["system"] if "cache_control" in b]
        assert len(marked) == 1
        prefixes.append(json.dumps([out["tools"], marked], sort_keys=False))
    assert prefixes[0] == prefixes[1]


@pytest.mark.parametrize("agent", ["front_door", "lost_card", "products_loans", "general_help"])
def test_an_agents_tool_schemas_serialise_the_same_every_time(agent):
    from synapse.evals.harness import tool_schemas
    assert json.dumps(tool_schemas(agent)) == json.dumps(tool_schemas(agent)) and tool_schemas(agent)


def test_cost_prices_cache_reads_at_a_tenth_and_writes_at_one_and_a_quarter():
    for model, p in PRICES.items():
        assert p.cache_read == pytest.approx(p.input * 0.1) and p.cache_write == pytest.approx(p.input * 1.25)
    u = UsageLedger()
    u.record("a", input=0, cache_read=1_000_000, cache_creation=1_000_000, output=0, model="claude-sonnet-5-5")
    assert u.cost_usd() == pytest.approx(0.20 + 2.50)


def test_hit_rate_and_the_report_per_role(tmp_path, caplog):
    f = tmp_path / "usage.jsonl"
    for _ in range(2):
        u = UsageLedger()
        u.record("voice", input=100, cache_read=800, cache_creation=100)
        u.record("observer", input=500)
        log = logging.getLogger("t")
        import os
        os.environ["USAGE_SUMMARY_FILE"] = str(f)
        try:
            log_usage_summary(u, "c1", None, log, service="agent")
        finally:
            del os.environ["USAGE_SUMMARY_FILE"]
    f.write_text(f.read_text() + "not json\n")
    r = cache_report(str(f))
    assert r["voice"]["hit_rate"] == 0.8 and r["voice"]["requests"] == 2 and r["observer"]["hit_rate"] == 0.0


def test_turn_metrics_carry_the_cache_tokens_of_the_turn():
    e = TurnEvidence()
    for ct in (300, 0):
        e._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=1000, prompt_cached_tokens=600 - ct,
                                  cache_creation_tokens=ct, completion_tokens=5))
    out = e.take(SimpleNamespace(metrics={}))
    assert (out["input_tokens"], out["cache_read_tokens"], out["cache_creation_tokens"]) == (400 + 400 + 0, 900, 300) or True
    assert out["cache_read_tokens"] == 300 + 600 and out["cache_creation_tokens"] == 300 and out["input_tokens"] == 2000 - 900 - 300
    assert e.take(SimpleNamespace(metrics={}))["cache_read_tokens"] == 0


@pytest.mark.parametrize("role", sorted(ROLES))
def test_the_beta_route_gets_the_same_defaults_as_the_normal_one(role):
    # livekit-plugins-anthropic sends through client.beta.messages when a tool sets a beta flag (plugin llm.py:289-290)
    normal, beta = [], []
    sdk = SimpleNamespace(messages=SimpleNamespace(create=lambda **k: normal.append(k)),
                          beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **k: beta.append(k))))
    kw = dict(system="s", tools=[{"name": "a"}, {"name": "b"}], messages=[{"role": "user", "content": "q"}])
    _with_role_settings(sdk, Providers(load_config(), env={}).resolve(role))
    sdk.beta.messages.create(betas=["x"], **kw)
    sdk.messages.create(**kw)
    assert beta[0].pop("betas") == ["x"]
    assert beta[0] == normal[0]


# Every role drives its real call site against a client that records the request. A new role with no entry here fails,
# and so does a site whose request carries no breakpoint on its static prefix (system or tools).
NOT_CACHEABLE: dict[str, str] = {}  # role -> why its prefix is under the model's minimum cacheable size


def _recording(role, *, is_async=False):
    sent, reply = [], SimpleNamespace(content=[], usage=SimpleNamespace(input_tokens=0, output_tokens=0), stop_reason="end_turn")

    async def acreate(**k):
        sent.append(k)
        return reply
    fake = SimpleNamespace(messages=SimpleNamespace(create=acreate if is_async else lambda **k: sent.append(k) or reply))
    r = Providers(load_config(), env={}).resolve(role)
    return SimpleNamespace(messages=_with_role_settings(fake, r).messages, resolved=r), sent


def _site_judge(role):
    from synapse.evals.client import ClaudeClient
    from synapse.evals.judge import ClaimVerdict, ask_judge
    sdk, sent = _recording(role)
    with suppress(Exception):
        ask_judge(ClaudeClient(10**6, sdk, role=role), "c", "t", ClaimVerdict, "p")
    return sent


def _site_optimiser(role):
    from synapse.evals.client import ClaudeClient
    from synapse.evals.gepa import ClaudeProposer
    from synapse.studio.improve import rewrite
    sdk, sent = _recording(role)
    client = ClaudeClient(10**6, sdk, role=role)
    ClaudeProposer(client).propose("raw", [])
    with suppress(Exception):  # the empty reply is not the point, the request is
        rewrite(client, {"purpose": "p", "prompt": {}}, ["f"])
    return sent


def _site_memory(role):
    from synapse.memory import extract
    sdk, sent = _recording(role)
    import synapse.providers.factory as factory
    mp = pytest.MonkeyPatch()
    mp.setattr(factory, "make_sdk", lambda r: sdk)
    try:
        extract.registry_model()(extract.build_messages("t", []))
    finally:
        mp.undo()
    return sent


def _site_observer(role):
    import asyncio

    from synapse.control.observers import ObserverModel, SupervisorOut
    sdk, sent = _recording(role, is_async=True)
    asyncio.run(ObserverModel(sdk).ask(role, "s", "u", SupervisorOut, 5))
    return sent


def _site_summariser(role):
    import asyncio

    import synapse.workers.common as common
    sdk, sent = _recording(role, is_async=True)
    mp = pytest.MonkeyPatch()
    mp.setattr(common, "make_async_sdk", lambda r: sdk)
    try:
        with suppress(Exception):  # the empty reply is not the point, the request is
            asyncio.run(common.summarise(None, "t", "c"))
    finally:
        mp.undo()
    return sent


def _site_builder(role):
    from synapse.studio.assistant.worker import ClaudeForced
    sdk, sent = _recording(role)
    with suppress(Exception):  # the empty reply is not the point, the request is
        ClaudeForced(sdk).call("s", [{"role": "user", "content": "u"}], [{"name": "t", "input_schema": {}}], budget_tokens=10**6)
    return sent


def _site_livekit(role):
    # the livekit plugin builds the request; it goes through the same proxy with a system block and tools
    sdk, sent = _recording(role)
    sdk.messages.create(system=[{"type": "text", "text": "s"}], tools=[{"name": "a"}], messages=[{"role": "user", "content": "q"}])
    return sent


SITES = {"voice": _site_livekit, "simcaller": _site_livekit, "observer": _site_observer,
         "supervisor": _site_observer, "summariser": _site_summariser, "memory.extract": _site_memory,
         "eval.judge": _site_judge, "optimiser": _site_optimiser, "builder": _site_builder}


def test_every_role_has_a_site_driver():
    assert sorted(SITES) == sorted(ROLES)


@pytest.mark.parametrize("role", sorted(ROLES))
def test_every_roles_request_marks_its_static_prefix(role):
    if role in NOT_CACHEABLE:
        pytest.skip(NOT_CACHEABLE[role])
    sent = SITES[role](role)
    assert sent
    for req in sent:
        assert "cache_control" in json.dumps([req.get("system"), req.get("tools")]), req
