"""Metering is structural: every role emits a UsageEvent through its real construction path, and no code outside
providers/ and tls/ builds a model SDK that would skip the Meter (risk-containment 4.2)."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest
from livekit.agents.metrics import LLMMetrics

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
