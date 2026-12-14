"""Metering is structural: every role emits a UsageEvent through its real construction path, and no code outside
providers/ and tls/ builds a model SDK that would skip the Meter (risk-containment 4.2)."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest
from livekit.agents.metrics import LLMMetrics
from livekit.agents.metrics.base import Metadata

import synapse.usage as u
from synapse.providers.factory import make_async_sdk, make_sdk
from synapse.providers.roles import ROLES
from synapse.workers.common import TurnEvidence

ROOT = Path(__file__).resolve().parents[1]
REPLY = SimpleNamespace(content=[], usage=SimpleNamespace(input_tokens=1, output_tokens=1))


@pytest.fixture
def events(monkeypatch):
    got: list = []
    monkeypatch.setattr(u, "_SINKS", [got.append])
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(var, raising=False)

    async def acreate(**kw):
        return REPLY
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=lambda **k: REPLY)))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=acreate)))
    return got


@pytest.mark.parametrize("role", sorted(r for r in ROLES if r != "voice"))
def test_every_sdk_role_emits_an_event_sync_and_async(role, events):
    make_sdk(role).messages.create(max_tokens=1, messages=[])
    asyncio.run(make_async_sdk(role).messages.create(max_tokens=1, messages=[]))
    assert [e.role for e in events] == [role, role]


def test_voice_emits_through_the_livekit_metrics_listener(events):
    ev = TurnEvidence()
    ev._metric(LLMMetrics(label="x", request_id="r", timestamp=0, duration=1, ttft=.1, cancelled=False, completion_tokens=7,
                          prompt_tokens=100, prompt_cached_tokens=0, cache_creation_tokens=0, total_tokens=107, tokens_per_second=1))
    assert [e.role for e in events] == ["voice"] and events[0].ttft_s == pytest.approx(.1)


SDK_BUILDERS = {"Anthropic", "AsyncAnthropic", "AnthropicBedrock", "AsyncAnthropicBedrock", "AnthropicVertex", "AsyncAnthropicVertex",
                "OpenAI", "AsyncOpenAI", "AzureOpenAI", "AsyncAzureOpenAI"}
OPENAI_CLIENTS = {"Client", "AsyncClient"}  # openai.Client(...) only: httpx.Client is not one
EXEMPT = ("synapse/providers/", "synapse/tls/")  # providers builds every model SDK; tls/clients.py is the speech plugins' client


def direct_sdk_calls(src: str) -> list[int]:
    """Lines that build a provider SDK (or a livekit plugin LLM, which builds one) directly."""
    out = []
    for n in ast.walk(ast.parse(src)):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        base = ast.unparse(f.value) if isinstance(f, ast.Attribute) else ""
        if name in SDK_BUILDERS or (name in OPENAI_CLIENTS and base == "openai") or (name == "LLM" and ("anthropic" in base or "openai" in base)):
            out.append(n.lineno)
    return out


def test_no_model_sdk_is_built_outside_the_provider_layer():
    bad = []
    for p in sorted((ROOT / "synapse").rglob("*.py")) + sorted((ROOT / "scripts").rglob("*.py")) + sorted((ROOT / "deploy").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if not rel.startswith(EXEMPT):
            bad += [f"{rel}:{n}" for n in direct_sdk_calls(p.read_text(encoding="utf-8"))]
    assert not bad, "build the SDK through synapse.providers.factory so the Meter sees every request:\n" + "\n".join(bad)


@pytest.mark.parametrize("src", ["anthropic.Anthropic(api_key='k')", "client = anthropic.AsyncAnthropic()", "openai.AsyncClient(base_url=u)",
                                 "openai.OpenAI()", "from anthropic import Anthropic\nAnthropic()", "lk_anthropic.LLM(model='m')",
                                 "lk_openai.LLM(model='m')"])
def test_the_pattern_catches_a_direct_sdk(src):
    assert direct_sdk_calls(src)


@pytest.mark.parametrize("src", ["httpx.Client()", "make_sdk('voice')", "sdk.messages.create(max_tokens=1)", "cls = anthropic.Anthropic"])
def test_the_pattern_passes_ordinary_code(src):
    assert not direct_sdk_calls(src)


def _llm_metrics(model_name: str | None = None, label: str = "x"):
    return LLMMetrics(label=label, request_id="r", timestamp=0, duration=1, ttft=.1, cancelled=False, completion_tokens=7,
                      prompt_tokens=100, prompt_cached_tokens=0, cache_creation_tokens=0, total_tokens=107, tokens_per_second=1,
                      **({"metadata": Metadata(model_name=model_name)} if model_name else {}))


def test_voice_rows_name_the_entry_and_carry_the_prefix_hash(events):
    from synapse.providers.config import ProvidersConfig
    from synapse.providers.factory import make_livekit_llm
    from synapse.providers.registry import Providers
    cfg = {"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
                                         "b": {"kind": "anthropic-login", "model": "claude-sonnet-5-5"}},
           "roles": {"voice": {"provider": "a", "fallback": ["b"]}}}
    llm = make_livekit_llm("voice", registry=Providers(ProvidersConfig.model_validate(cfg), env={}))
    label_of = {e: k for k, e in llm.synapse_entries.items()}
    assert set(label_of) == {"a", "b"}
    ev = TurnEvidence()
    ev.attach(SimpleNamespace(llm=llm))
    ev.prefix_sha = "0123456789abcdef"
    ev._metric(_llm_metrics("claude-sonnet-5-5", label_of["b"]))
    ev._metric(_llm_metrics("claude-haiku-5-5", label_of["a"]))
    ev._metric(_llm_metrics())  # a label no entry owns: no entry named
    assert [e.entry for e in events] == ["b", "a", ""] and {e.prefix_sha for e in events} == {"0123456789abcdef"}


def test_the_voice_prefix_hash_ignores_tool_order_and_holds_no_text():
    from synapse.providers.factory import voice_prefix_sha
    sha = voice_prefix_sha("You are the front door.", ["transfer", "end_call"])
    assert sha == voice_prefix_sha("You are the front door.", ["end_call", "transfer"])
    assert sha != voice_prefix_sha("You are the back door.", ["end_call", "transfer"])
    assert len(sha) == 16 and "front door" not in sha


def test_two_entries_sharing_a_model_each_name_their_own_rows(events):
    """The primary and its fallback are one model through two entries (a login and a key): the model name cannot tell them apart."""
    from synapse.providers.config import ProvidersConfig
    from synapse.providers.factory import make_livekit_llm
    from synapse.providers.registry import Providers
    cfg = {"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
                                         "b": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}},
           "roles": {"voice": {"provider": "a", "fallback": ["b"]}}}
    llm = make_livekit_llm("voice", registry=Providers(ProvidersConfig.model_validate(cfg), env={}))
    label_of = {e: k for k, e in llm.synapse_entries.items()}
    assert set(label_of) == {"a", "b"}
    ev = TurnEvidence()
    ev.attach(SimpleNamespace(llm=llm))
    for n in ("b", "a"):
        ev._metric(_llm_metrics("claude-haiku-5-5", label_of[n]))
    assert [e.entry for e in events] == ["b", "a"]
    assert [i.label for i in llm._llm_instances] == [label_of["a"], label_of["b"]]  # the label livekit puts on each event


def _entries_llm():
    from fake_llm import FakeLLM
    llm = FakeLLM([])
    llm.synapse_entries = {"x": "b"}
    return llm


def test_a_flow_calls_step_guard_forwards_the_entries(events):
    from synapse.workers.flow_engine import StepGuardLLM
    ev = TurnEvidence()
    ev.attach(SimpleNamespace(llm=StepGuardLLM(_entries_llm(), lambda: None)))
    ev._metric(_llm_metrics("claude-sonnet-5-5", "x"))
    assert [e.entry for e in events] == ["b"]


def test_an_agents_own_model_names_its_entry(events):
    from synapse.providers.config import ProvidersConfig
    from synapse.providers.registry import Providers
    from synapse.workers.providers_wiring import agent_models
    cfg = {"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
                                         "b": {"kind": "anthropic-login", "model": "claude-sonnet-5-5"}},
           "roles": {"summariser": {"provider": "b"}}}
    ev = TurnEvidence()
    agent_models(SimpleNamespace(evidence=ev), Providers(ProvidersConfig.model_validate(cfg), env={}))("summariser")
    (label,) = ev.entries
    ev._metric(_llm_metrics("claude-sonnet-5-5", label))
    assert [e.entry for e in events] == ["b"]
