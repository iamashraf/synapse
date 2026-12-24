"""The prompt-cache warm-up at a hand-off (WARM_AT_HANDOFF=1): one 1-token request carrying the new agent's fixed prefix
(its system text up to the caller section, and its tools), sent while the first turn's search runs. It must be the cache key
of the real request, sent once per hand-off, never on a plain turn, and a failure must never reach the call."""
import asyncio
import json
import types

import pytest
from fake_llm import FakeLLM, call, say
from livekit.agents import llm
from provider_request import sent_body
from test_knowledge_agents import ISA, QI, ProductsLoans, kharness
from test_provider_first_token import fake, reg  # noqa: F401  (the fake endpoint fixture)

from synapse.providers.factory import CALLER_SECTION, make_livekit_llm, warm_prefix
from synapse.workers import prefix_warm
from synapse.workers.lines import CONTINUE
from seed_agents import FrontDoor

NOTE = "The caller is not verified yet."


def agent():
    return ProductsLoans()


def real_body(fake, tmp_path, a):
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content=a._base_instructions + CALLER_SECTION + NOTE)
    ctx.add_message(role="user", content="what is the rate on the cash isa")
    return sent_body(fake, tmp_path, ctx, tools=a.tools)


def warm_body(fake, tmp_path, a):
    model = make_livekit_llm("voice", registry=reg(fake, tmp_path, {"caching": "history"}))
    reply = asyncio.run(warm_prefix(model, a._base_instructions, a.tools))
    assert reply is not None
    return fake.bodies[-1]


def test_the_warm_request_has_the_cacheable_prefix_of_the_real_one(fake, tmp_path):
    a = agent()
    real, warm = real_body(fake, tmp_path, a), warm_body(fake, tmp_path, a)
    assert warm["tools"] == real["tools"] and warm["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    marked = [b for b in real["system"] if "cache_control" in b]
    assert marked and warm["system"] == marked  # the warm request holds only the marked fixed block


def test_the_warm_request_is_one_token_and_carries_no_caller_text(fake, tmp_path):
    warm = warm_body(fake, tmp_path, agent())
    assert warm["max_tokens"] == 1 and not warm.get("stream")
    assert warm["messages"] == [{"role": "user", "content": "."}]
    assert CALLER_SECTION not in json.dumps(warm)


def test_a_model_that_is_not_an_anthropic_one_is_not_warmed():
    assert asyncio.run(warm_prefix(FakeLLM(), "text", [])) is None


def test_the_warm_request_is_metered_as_one_usage_event(fake, tmp_path, monkeypatch):
    from synapse import usage
    seen = []
    monkeypatch.setattr(usage, "emit", seen.append)
    warm_body(fake, tmp_path, agent())
    assert [(e.role, e.input, e.output) for e in seen] == [("voice", 1, 1)]


@pytest.fixture
def warmed(monkeypatch):
    """prefix_warm with the flag on and a recorder in place of the provider request."""
    sent = []

    async def record(model, system, tools):
        sent.append((system, [t.id for t in tools]))
        return types.SimpleNamespace(model="m", usage=types.SimpleNamespace(
            input_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=2000, output_tokens=1))
    monkeypatch.setattr(prefix_warm, "WARM_AT_HANDOFF", True)
    monkeypatch.setattr(prefix_warm, "warm_prefix", record)
    return sent


def handoff(tmp_path, **kw):
    h = kharness(tmp_path, knowledge={QI: ISA}, start=FrontDoor, active="front_door",
                 responses=[call(QI, "transfer", target="products_loans"), say(CONTINUE, "The Cash ISA pays 3.10% AER [1].")], **kw)
    h.deps.knowledge = h.knowledge.client(h.call_id, "front_door")
    return h


def test_a_handoff_to_a_knowledge_agent_warms_its_prefix_once(tmp_path, warmed):
    h = handoff(tmp_path)
    h.run(QI)
    h.run("and for how long")
    assert len(warmed) == 1 and warmed[0][0] == ProductsLoans()._base_instructions


def test_the_warm_tokens_are_counted_once_under_their_own_label(tmp_path, warmed):
    h = handoff(tmp_path)
    h.run(QI)
    assert h.deps.evidence.ledger.agents()["warm"].cache_creation == 2000
    assert h.deps.evidence.ledger.agents()["warm"].requests == 1


def test_a_plain_turn_and_a_call_start_do_not_warm(tmp_path, warmed):
    h = kharness(tmp_path, knowledge={QI: ISA}, responses=[say(QI, "The Cash ISA pays 3.10% AER [1].")])
    h.run(QI)
    assert warmed == []


def test_with_the_flag_off_nothing_is_sent(tmp_path, warmed, monkeypatch):
    monkeypatch.setattr(prefix_warm, "WARM_AT_HANDOFF", False)
    handoff(tmp_path).run(QI)
    assert warmed == []


def test_a_chat_hand_off_is_not_warmed(tmp_path, warmed):
    handoff(tmp_path, channel="chat").run(QI)
    assert warmed == []


def test_a_failed_warm_request_never_reaches_the_call(tmp_path, monkeypatch):
    async def boom(*a):
        raise RuntimeError("provider down")
    monkeypatch.setattr(prefix_warm, "WARM_AT_HANDOFF", True)
    monkeypatch.setattr(prefix_warm, "warm_prefix", boom)
    h = handoff(tmp_path)
    h.run(QI)
    assert h.assistant_texts()[-1].startswith("The Cash ISA pays 3.10% AER")


@pytest.mark.parametrize("error, level", [(AttributeError("_opts"), "WARNING"), (TypeError("arg"), "WARNING"), (RuntimeError("down"), "DEBUG")])
def test_an_sdk_shaped_failure_is_a_warning_once_per_process_and_any_other_a_debug(monkeypatch, caplog, error, level):
    async def boom(*a):
        raise error
    monkeypatch.setattr(prefix_warm, "warm_prefix", boom)
    monkeypatch.setattr(prefix_warm, "_sdk_warned", False)
    deps = types.SimpleNamespace(call_id="c1")
    agent = types.SimpleNamespace(model=lambda: None, _base_instructions="", tools=[])
    caplog.set_level("DEBUG", logger=prefix_warm.log.name)

    async def twice():
        await prefix_warm._warm(agent, deps)
        await prefix_warm._warm(agent, deps)
    asyncio.run(twice())
    levels = [r.levelname for r in caplog.records if r.name == prefix_warm.log.name]
    assert levels == ([level, "DEBUG"] if level == "WARNING" else ["DEBUG", "DEBUG"])


def test_closing_the_call_cancels_a_warm_request_still_running(tmp_path, monkeypatch):
    ended = []

    async def hangs(*a):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise
    monkeypatch.setattr(prefix_warm, "WARM_AT_HANDOFF", True)
    monkeypatch.setattr(prefix_warm, "warm_prefix", hangs)
    h = handoff(tmp_path)
    h.run(QI)
    assert ended == []
    h.close()
    assert ended == ["cancelled"]
