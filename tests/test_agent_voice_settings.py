"""Voice, turn-taking, limits and model of an agent definition: each one changes the call."""
import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import AgentSession

from fake_llm import FakeLLM
from synapse.callstate import flowstate
from synapse.flow import machine
from synapse.providers.config import load_config
from synapse.providers.registry import Providers
from synapse.providers.roles import role_names_valid
from synapse.workers import defined_agent as da, pace, pinned, providers_wiring
from test_defined_agent import AGENT, pin

SET = dict(voice={"speed": 1.1}, turn={"min_delay_s": 0.8, "interruptions": False},
           limits={"max_turns": 7, "max_tool_steps": 1}, model_role=f"voice.{AGENT}")


@pytest.fixture(autouse=True)
def clean():
    pinned._built.clear()
    yield
    providers_wiring.serve_agents()


def build(**kw):
    return da.DefinedAgent(pinned.build(AGENT, pin(**kw)))


def test_the_agent_carries_its_own_model_voice_and_interruptions():
    model, speech, asked = FakeLLM([]), object(), []
    providers_wiring.serve_agents(llm=lambda role: asked.append(role) or (model, False),
                                  tts=lambda speed: asked.append(speed) or None)
    a = build(**SET)
    assert asked == [f"voice.{AGENT}", 1.1]
    assert a.llm is model and a.sampling is False and a.allow_interruptions is False
    assert (a.min_delay_s, a.max_tool_steps) == (0.8, 1)


def test_the_session_takes_endpointing_and_the_tool_cap_on_enter_and_gives_them_back():
    async def run():
        session = AgentSession(llm=FakeLLM([]), userdata=SimpleNamespace(digit_pace=None))
        build(**SET)._pace_session(session)
        assert session.options.max_tool_steps == 1 and session.options.endpointing["min_delay"] == 0.8
        build(turn={"min_delay_s": 0.4, "interruptions": True})._pace_session(session)
        assert session.options.max_tool_steps == 3 and session.options.endpointing["min_delay"] == 0.4
    asyncio.run(run())


def test_digit_pace_ends_on_the_agents_own_delay():
    sent = []
    session = SimpleNamespace(current_agent=build(**SET), update_options=lambda **kw: sent.append(kw["endpointing_opts"]))
    p = pace.DigitPace(session, pace.Settings(digit_pace=True), later=lambda *_: SimpleNamespace(cancel=lambda: None))
    p.arm()
    p.release()
    assert sent[-1] == {"min_delay": 0.8, "max_delay": 2.5}


def providers(tmp_path, roles: str) -> Providers:
    path = tmp_path / "providers.toml"
    path.write_text('default="a"\n[providers.a]\nkind="openai-compatible"\nmodel="m"\nbase_url="http://127.0.0.1:11434/v1"\n'
                    '[providers.b]\nkind="openai-compatible"\nmodel="n"\nbase_url="http://127.0.0.1:11434/v1"\n' + roles)
    return Providers(load_config(path))


def test_a_console_agents_voice_role_is_accepted_and_falls_back_to_voice(tmp_path):
    assert role_names_valid("voice.card_helper") and not role_names_valid("voice.Card-1")
    assert providers(tmp_path, '[roles.voice]\nprovider="b"\n').resolve("voice.card_helper").entry_name == "b"
    own = providers(tmp_path, '[roles."voice.card_helper"]\nprovider="b"\n')
    assert own.resolve("voice.card_helper").model == "n"
    assert "voice.card_helper" in providers_wiring.check_roles(own)._results


def test_an_agents_own_model_is_counted_like_the_calls(tmp_path):
    heard = []
    reg = providers(tmp_path, '[roles."voice.card_helper"]\nprovider="b"\n')
    deps = SimpleNamespace(engine=None, evidence=SimpleNamespace(listen=heard.append))
    model, _ = providers_wiring.agent_models(deps, reg)("voice.card_helper")
    assert heard == [model]


def test_only_a_configured_own_role_builds_a_second_model(tmp_path):
    reg = providers(tmp_path, '[roles."voice.card_helper"]\nprovider="b"\n')
    make = providers_wiring.agent_models(SimpleNamespace(engine=None), reg)
    assert make("voice") is None and make("voice.other_agent") is None
    model, _ = make("voice.card_helper")
    assert model.model == "n" and make("voice.card_helper")[0] is model


@pytest.mark.parametrize(("step_limit", "agent_limit", "over_at"), [(20, 7, 8), (6, 30, 7)])
def test_max_turns_is_the_smaller_of_step_and_definition(step_limit, agent_limit, over_at):
    from synapse.flow.model import AgentStep
    step = AgentStep(type="agent", agent=AGENT, tools=[], max_turns=step_limit, timeout_s=60,
                     on={"timeout": "bye", "max_turns": "bye"})
    doc = SimpleNamespace(steps={"help": step})
    part = {"studio": {"agents": {AGENT: {"definition": {"limits": {"max_turns": agent_limit}}}}}}
    assert flowstate.agent_cap(part, doc, "help") == agent_limit
    pos = machine.Position("help", 0, 60, 0, 0, True)
    for n in range(1, over_at + 1):
        pos, over = machine.turn(doc, pos, 0, flowstate.agent_cap(part, doc, "help"))
        assert (over == "max_turns") == (n == over_at)
