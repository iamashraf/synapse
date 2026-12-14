"""The Meter in BoundSDK.create: every request through a provider SDK emits one UsageEvent (risk-containment T2)."""
import asyncio
from types import SimpleNamespace

import anthropic
import pytest

import synapse.usage as u
from synapse.providers import factory
from synapse.providers.factory import CALLER_SECTION, make_async_sdk, make_sdk


def reply(text="hi", tool=False, **usage):
    use = dict(input_tokens=100, output_tokens=20, cache_read_input_tokens=50, cache_creation_input_tokens=10, **usage)
    block = SimpleNamespace(type="tool_use", name="t", input={}) if tool else SimpleNamespace(type="text", text=text)
    return SimpleNamespace(content=[block], usage=SimpleNamespace(**use))


@pytest.fixture
def events(monkeypatch):
    got: list = []
    monkeypatch.setattr(u, "_SINKS", [got.append])
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    return got


def fake(monkeypatch, result):
    """Both SDK classes replaced by one that answers `result` (a reply, or an exception to raise)."""
    async def acreate(**kw):
        if isinstance(result, Exception):
            raise result
        return result

    def create(**kw):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=acreate)))


def test_sync_create_emits_one_event_with_role_entry_model_and_counts(events, monkeypatch):
    fake(monkeypatch, reply())
    sdk = make_sdk("summariser")
    sdk.messages.create(max_tokens=5, messages=[])
    (e,) = events
    assert (e.role, e.entry, e.model, e.kind) == ("summariser", sdk.resolved.entry_name, sdk.resolved.model, sdk.resolved.kind)
    assert (e.input, e.cache_read, e.cache_write, e.output, e.outcome, e.batch) == (100, 50, 10, 20, "ok", False)
    assert e.seconds is not None and e.ttft_s is None and e.cost_micro is not None and not e.tool_use


def test_async_create_emits_one_event(events, monkeypatch):
    fake(monkeypatch, reply(tool=True))
    sdk = make_async_sdk("observer")
    asyncio.run(sdk.messages.create(max_tokens=5, messages=[]))
    (e,) = events
    assert (e.role, e.input, e.tool_use) == ("observer", 100, True)


def test_an_error_emits_an_error_event_and_still_raises(events, monkeypatch):
    fake(monkeypatch, RuntimeError("boom"))
    sdk = make_sdk("memory.extract")
    with pytest.raises(RuntimeError):
        sdk.messages.create(max_tokens=5, messages=[])
    (e,) = events
    assert (e.role, e.outcome, e.input, e.output, e.cost_micro) == ("memory.extract", "error", 0, 0, 0)


def test_a_reply_with_no_usage_is_an_estimated_event_of_zero_counts(events, monkeypatch):
    fake(monkeypatch, SimpleNamespace(content=[]))
    make_sdk("builder").messages.create(max_tokens=5, messages=[])
    assert (events[0].outcome, events[0].input) == ("estimated", 0)


def test_a_failing_sink_does_not_fail_the_request(events, monkeypatch):
    monkeypatch.setattr(u, "_SINKS", [lambda e: 1 / 0])
    fake(monkeypatch, reply())
    assert make_sdk("builder").messages.create(max_tokens=5, messages=[]).content


def test_the_event_never_holds_the_request_or_reply_text(events, monkeypatch):
    fake(monkeypatch, reply(text="REPLY-MARKER"))
    make_sdk("builder").messages.create(max_tokens=5, system="SYSTEM-MARKER", messages=[{"role": "user", "content": "USER-MARKER"}])
    assert not {"REPLY-MARKER", "SYSTEM-MARKER", "USER-MARKER"} & set(repr(events[0]).split("'"))
    assert all(m not in repr(events[0]) for m in ("REPLY-MARKER", "SYSTEM-MARKER", "USER-MARKER"))


def test_prefix_sha_ignores_the_caller_section_and_follows_the_fixed_head(events, monkeypatch):
    fake(monkeypatch, reply())
    sdk = make_sdk("voice")
    tools = [{"name": "t", "input_schema": {}}]
    for system in ("HEAD" + CALLER_SECTION + "alice", "HEAD" + CALLER_SECTION + "bob", "OTHER" + CALLER_SECTION + "alice"):
        sdk.messages.create(max_tokens=5, system=system, tools=tools, messages=[])
    a, b, c = (e.prefix_sha for e in events)
    assert a and a == b and a != c
    assert "HEAD" not in a


def test_a_request_with_no_system_has_no_prefix_sha(events, monkeypatch):
    fake(monkeypatch, reply())
    make_sdk("voice").messages.create(max_tokens=5, messages=[])
    assert events[0].prefix_sha is None


def test_a_step_change_changes_the_voice_prefix_sha(tmp_path):
    from fake_llm import say
    from session_harness import harness
    from test_worker_flow import flows_for
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[say("hi", "Hello.")])
    h.run("hi")
    agent = h.session.current_agent
    first = h.evidence.prefix_sha
    assert first and len(first) == 16
    from synapse.providers.factory import voice_prefix_sha
    assert first == voice_prefix_sha(agent._base_instructions, [t.id for t in agent.tools])
    h.runner.run(agent.use_step(agent._step.model_copy(update={"tools": []})))
    assert h.evidence.prefix_sha != first
