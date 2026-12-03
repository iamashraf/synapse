"""The text-mode call on a fake OpenAI-compatible provider: the same handoff and freeze confirmation as with the fake
model, and what the caller hears when a provider is refused or down."""
import asyncio

from fake_openai_server import FakeOpenAI, Status, Text, ToolCall
from session_harness import fake_job_ctx, harness, openai_providers, run_shutdown
from synapse.providers.registry import Providers
from synapse.workers import agent, lines
from synapse.workers import providers_wiring as pw


def test_handoff_and_freeze_confirmation_complete_on_the_fake_openai_provider(tmp_path):
    script = [ToolCall("transfer", '{"target":"lost_card"}'), Text("Which card is it?"),
              ToolCall("request_freeze", '{"card":"card-1"}'), Text("Okay.")]
    with FakeOpenAI(script) as srv:
        h = harness(tmp_path, verified=True, providers=openai_providers(srv, tmp_path))
        h.run("I lost my card")
        assert any(i.type == "agent_handoff" and i.new_agent_id == "lost_card" for i in h._items())
        h.run("freeze card one")
        h.run("Yes please")
    assert h.record()["active"] == "lost_card" and h.record()["done"] == ["froze debit card"]
    assert ("freeze_card", "allowed") in [(a["action"], a["outcome"]) for a in h.audit()]
    assert {r["model"] for r in srv.requests} == {"fake-model"}  # every model request went to the fake provider
    assert all(r.authorization == "Bearer local" for r in srv.requests)


def test_role_not_ok_means_transfer_speaks_the_fixed_line_and_calls_nothing(tmp_path):
    with FakeOpenAI([ToolCall("transfer", '{"target":"lost_card"}'), Text("never")]) as srv:
        p = openai_providers(srv, tmp_path, roles={"voice.lost_card": {"provider": "unprobed"}},
                             extra={"unprobed": {"model": "other-model"}})  # no probe record for it: voice.lost_card refused
        h = harness(tmp_path, verified=True, providers=p)
        assert not h.deps.provider_report.ok("voice.lost_card") and h.deps.provider_report.ok("voice.front_door")
        calls = []
        real = h.deps.client.request_handoff
        h.deps.client.request_handoff = lambda t: calls.append(t) or real(t)
        h.run("I lost my card")
    assert lines.TRANSFER_NOT_POSSIBLE in [s.text for s in h.says] and calls == []
    assert not any(i.type == "agent_handoff" and i.new_agent_id == "lost_card" for i in h._items())


def test_provider_500_raises_the_session_error_event_and_the_call_stays(tmp_path, caplog):
    key = tmp_path / "key"
    key.write_text("SENTINEL-KEY")
    key.chmod(0o600)
    with FakeOpenAI([Status(500), Status(500), Status(500)]) as srv:
        h = harness(tmp_path, providers=openai_providers(srv, tmp_path, secret_file=str(key)))
        errors = []
        h.session.on("error", errors.append)
        try:
            h.run("hello")
        except Exception:
            pass  # the run reports the model error; what matters is the event and that the session lives
        assert h.session.current_agent is not None and h.session._started
    assert errors and errors[0].error.type == "llm_error" and srv.requests[0].authorization == "Bearer SENTINEL-KEY"
    assert "SENTINEL-KEY" not in caplog.text and "SENTINEL-KEY" not in str(errors[0])


def test_provider_down_at_call_start_speaks_model_unavailable_then_ends(monkeypatch, tmp_path):
    ctx = fake_job_ctx(monkeypatch)
    down = Providers(openai_providers_down(), env={})  # nothing listens on that port, and no fallback is set
    monkeypatch.setattr(pw, "Providers", lambda cfg: down)
    monkeypatch.setattr(pw, "load_config", lambda: None)

    async def go():
        await agent.entrypoint(ctx)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.said == [lines.MODEL_UNAVAILABLE] and ctx.shutdown_reason == "model unavailable"
    assert ctx.closed_reason == "agent_fault"  # call-state ends the call on it and deletes the room the caller is left in
    assert ctx.start_kwargs["agent"].__class__.__name__ == "Agent"  # not the front door: no greeting, no model call


def openai_providers_down():
    from synapse.providers.config import ProvidersConfig
    return ProvidersConfig.model_validate({"default": "d", "providers": {"d": {
        "kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}}})
