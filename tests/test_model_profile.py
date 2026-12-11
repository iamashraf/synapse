"""The model profile switch (SYNAPSE_MODEL_PROFILE=cloud|local): which file is used, that the local profile can never reach
the cloud, the forced-tool and thinking options as entry data, local prices, the escalation data and the stronger judge."""
import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path

import anthropic
import pytest

from fake_claude import AsyncFakeSDK, FakeSDK, text_reply, tool_reply
from fake_openai_server import FakeOpenAI, Text, ToolCall
from second_agent import second_agent  # noqa: F401
from synapse.control.observers import ObserverModel, SentimentOut
from synapse.control.service import CappedModel
from synapse.control.spend import DaySpend
from synapse.evals.judge import JudgeError, Verdict, ask_judge
from synapse.evals.client import ClaudeClient
from synapse.evals.regate import build_client
from synapse.providers import factory, probe
from synapse.providers import roles as agent_roles
from synapse.providers.adapters import OpenAICompatSDK
from synapse.providers.capabilities import ProbeRecord, config_hash, probe_path
from synapse.providers.config import ConfigError, ProvidersConfig, load_config
from synapse.providers.gating import UNGATED_ENV
from synapse.providers.registry import Providers
from synapse.providers.roles import ROLES
from synapse.usage import UsageLedger

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "deploy" / "providers.local.toml"
CLOUD = ROOT / "deploy" / "providers.toml"
COMPAT = {"kind": "openai-compatible", "model": "qwen3:1.7b", "base_url": "http://127.0.0.1:11434/v1", "prices": "free",
          "capabilities": {"usage": "exact"}}
VERDICT = {"name": "Verdict", "description": "Record.", "input_schema": Verdict.model_json_schema()}
HELLO = [{"role": "user", "content": "hi"}]


def _toml(d: dict) -> str:
    """Enough TOML for one entry: strings, booleans and one level of inline table."""
    val = lambda v: json.dumps(v) if not isinstance(v, dict) else "{ " + ", ".join(f"{k} = {val(x)}" for k, x in v.items()) + " }"  # noqa: E731
    return "\n".join(f"{k} = {val(v)}" for k, v in d.items())


def local_cfg(**providers) -> dict:
    return {"default": "t1", "policy": {"profile": "local"}, "providers": {"t1": COMPAT, **providers}}



def test_profile_selects_the_file_and_unset_keeps_the_cloud_file():
    assert load_config(env={}).policy.profile == "cloud" and load_config(env={}).default == "claude"
    assert load_config(env={"SYNAPSE_MODEL_PROFILE": "cloud"}).providers["claude"].kind == "anthropic-login"
    cfg = load_config(env={"SYNAPSE_MODEL_PROFILE": "local"})
    assert cfg.policy.profile == "local" and cfg.default == "ollama-t2"


@pytest.mark.parametrize("bad", ["Local", "ollama", "local ", "1"])
def test_an_unknown_profile_stops_the_start(bad):
    with pytest.raises(ConfigError, match="SYNAPSE_MODEL_PROFILE"):
        load_config(env={"SYNAPSE_MODEL_PROFILE": bad})


def test_profile_local_on_the_cloud_file_is_refused_never_run():
    """The image bakes the cloud file: a container told local but handed that file must not start on it."""
    with pytest.raises(ConfigError, match="SYNAPSE_MODEL_PROFILE is local but the file.s policy profile is cloud"):
        load_config(env={"SYNAPSE_MODEL_PROFILE": "local", "SYNAPSE_PROVIDERS_FILE": str(CLOUD)})
    with pytest.raises(ConfigError, match="SYNAPSE_MODEL_PROFILE is cloud but"):
        load_config(env={"SYNAPSE_MODEL_PROFILE": "cloud", "SYNAPSE_PROVIDERS_FILE": str(LOCAL)})



@pytest.mark.parametrize("extra", [
    {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
    {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": "/k"},
    {"kind": "openai", "model": "gpt-x", "secret_file": "/k"},
    {"kind": "openai-compatible", "model": "m", "base_url": "https://models.example.com/v1"},
    {**COMPAT, "data_leaves_machine": True},
])
def test_local_profile_with_one_cloud_entry_refuses_to_start_even_unbound(tmp_path, extra):
    """Unbound too: make_sdk(entry=...) and the host-run evals (regate, loop, GEPA) can name any entry."""
    p = tmp_path / "providers.local.toml"
    p.write_text(f'default = "t1"\n[policy]\nprofile = "local"\n[providers.t1]\n{_toml(COMPAT)}\n[providers.cloudy]\n{_toml(extra)}\n')
    with pytest.raises(ConfigError, match="policy profile local: entry cloudy is Anthropic or leaves this machine"):
        load_config(p, env={"SYNAPSE_MODEL_PROFILE": "local"})


def test_local_refuses_a_client_rebuilt_as_anthropic():
    """The studio rebuilds the builder entry with replace(kind=anthropic-key): the client check still refuses it."""
    reg = Providers(ProvidersConfig.model_validate(local_cfg()), env={})
    r = replace(reg.resolve("builder"), kind="anthropic-key", secret_file="/k", base_url=None)
    with pytest.raises(ConfigError, match="local profile refuses"):
        reg.require_clean_anthropic_env(r)


def test_the_studio_assistant_claude_builders_still_refuse_under_local(monkeypatch):
    """The Claude path (the assistant's own key or the login) stays refused under local; build_model never takes it there."""
    from synapse.studio.assistant import model as M
    monkeypatch.setenv("SYNAPSE_MODEL_PROFILE", "local")
    monkeypatch.delenv("SYNAPSE_PROVIDERS_FILE", raising=False)
    for make in (M._sdk, M._sdk_login):
        with pytest.raises(ConfigError, match="local profile refuses"):
            make("/k")


def _no_anthropic_client(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("an Anthropic client was built under the local profile")
    monkeypatch.setattr(anthropic, "Anthropic", boom)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", boom)


def _probed(cfg: ProvidersConfig, root: Path, env: dict | None = None) -> Providers:
    """A passing probe record for every entry as configured, as `python -m synapse.providers probe` writes it (no server)."""
    checks = dict.fromkeys(("server_identity", "streaming", "tools", "forced_tool", "usage", "context_window"), True)
    for name, e in cfg.providers.items():
        probe._write(probe_path(name, root), ProbeRecord(name, e.model, config_hash(e), "2026-12-11T00:00:00+00:00", checks, passed=True))
    return Providers(cfg, env={} if env is None else env, root=root)


def test_the_studio_assistant_runs_on_the_builder_entry_under_local(tmp_path, monkeypatch, caplog):
    """No key file and no login: the builder role's own local entry, built as any role's. Unprobed, the role is refused."""
    from synapse.studio.assistant import model as M
    from synapse.studio.assistant.worker import AssistantWorker
    _no_anthropic_client(monkeypatch)
    cfg = load_config(env={"SYNAPSE_MODEL_PROFILE": "local"})
    assert isinstance(M.build_model({}, registry=Providers(cfg, env={}, root=tmp_path)), M.NoKey)
    assert "has not been probed" in caplog.text
    m = M.build_model({M.LOGIN_FLAG: "1"}, registry=_probed(cfg, tmp_path))  # the login flag does not override the entry
    assert isinstance(m, M.ClaudeForced) and m.credential_kind == "openai-compatible"
    assert (m.model, m._sdk.resolved.entry_name) == ("gpt-oss:20b", "ollama-t3")
    AssistantWorker(None, None, m, prompt="p", limits=None, clock=lambda: 0.0)  # the worker accepts it


def test_an_assistant_turn_reaches_a_local_server_with_all_its_tools(tmp_path):
    from synapse.studio.assistant import model as M, tools
    schemas = tools.wire_schemas()
    with FakeOpenAI([Text('{"tool": "say", "input": {"text": "Done."}}')]) as srv:
        cfg = ProvidersConfig.model_validate(local_cfg(t1={**COMPAT, "base_url": srv.base_url, "forced_tool_via": "response_format"}))
        # a real turn starts with the prefetched catalogue.read call and its result (worker.run_turn)
        history = [*HELLO, {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "catalogue_read", "input": {}}]},
                   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "{}"}]}]
        reply = M.build_model({}, registry=_probed(cfg, tmp_path)).call("s", history, schemas, budget_tokens=1_000_000)
    assert (reply.tool, reply.args) == ("say", {"text": "Done."})
    sent = srv.requests[0]["messages"]
    assert sent[2]["tool_calls"][0]["function"]["name"] == "catalogue_read" and sent[3]["role"] == "tool"
    union = srv.requests[0]["response_format"]["json_schema"]["schema"]["anyOf"]
    assert [b["properties"]["tool"]["const"] for b in union] == [s["name"] for s in schemas]


def test_no_cloud_calls_under_profile_local_at_the_registry(tmp_path, monkeypatch):
    """Every role (and a voice.<agent> and observer.<name>) of the shipped local file resolves to a local openai-compatible
    entry, passes the start-up check `python -m synapse.providers check` runs, and builds its SDK, client and LiveKit LLM
    with no Anthropic client, no login and no key. The voice prompts are gated for Haiku only: that gate is about prompt
    quality, not the provider binding, so it is waived here by its own override."""
    _no_anthropic_client(monkeypatch)
    agents = sorted(agent_roles.names())
    reg = _probed(load_config(env={"SYNAPSE_MODEL_PROFILE": "local"}), tmp_path, env={UNGATED_ENV: ",".join(agents)})
    every = [*reg.all_roles(), "voice.front_door", "observer.guardrail"]
    assert reg.startup_check(every, agents=agents).failed() == {}
    for role in every:
        r = reg.resolve(role)
        for name in (r.entry_name, *r.fallback, *([r.escalate] if r.escalate else [])):
            x = reg.resolve(role, entry=name)
            assert x.kind == "openai-compatible" and not x.data_leaves_machine, (role, name)
        sdk = factory.make_sdk(role, registry=reg)
        assert isinstance(sdk._inner, OpenAICompatSDK), role
        assert factory.make_client(role, budget_tokens=1000, registry=reg).resolved.kind == "openai-compatible", role
    assert type(factory.make_livekit_llm("voice", agent="front_door", registry=reg)).__module__.startswith("livekit.plugins.openai")
    assert all(row["data_leaves_machine"] is False and row["profile"] == "local" for row in reg.public_status())
    assert set(ROLES) <= set(reg.all_roles())


def test_relay_swaps_only_a_loopback_host_and_keeps_the_probe_hash():
    cfg = ProvidersConfig.model_validate(local_cfg(remote={**COMPAT, "base_url": "http://host.containers.internal:11434/v1"}))
    host, box = Providers(cfg, env={}), Providers(cfg, env={"SYNAPSE_MODEL_RELAY": "model-relay"})
    assert host.resolve("summariser").base_url == "http://127.0.0.1:11434/v1"
    assert box.resolve("summariser").base_url == "http://model-relay:11434/v1"
    assert not box.resolve("summariser").data_leaves_machine  # locality is the file's, not the relay name's
    assert box.resolve("summariser", entry="remote").base_url == "http://host.containers.internal:11434/v1"
    assert config_hash(cfg.providers["t1"]) == config_hash(box.cfg.providers["t1"])
    for bad in ("model-relay:80", "evil.example.com", "Model", "a/b"):
        with pytest.raises(ConfigError, match="SYNAPSE_MODEL_RELAY"):
            Providers(cfg, env={"SYNAPSE_MODEL_RELAY": bad}).resolve("summariser")



def test_escalate_names_another_entry_and_never_for_voice():
    t2 = {**COMPAT, "model": "qwen3:4b"}
    ok = ProvidersConfig.model_validate({**local_cfg(t2=t2), "roles": {"observer": {"escalate": "t2"}}})
    assert Providers(ok, env={}).resolve("observer").escalate == "t2"
    for roles, msg in (({"voice": {"escalate": "t2"}}, "never switches model mid-turn"),
                       ({"voice.lost_card": {"escalate": "t2"}}, "never switches model mid-turn"),
                       ({"observer": {"escalate": "nope"}}, "escalate names no other entry"),
                       ({"observer": {"escalate": "t1"}}, "escalate names no other entry")):
        with pytest.raises(ValueError, match=msg):
            ProvidersConfig.model_validate({**local_cfg(t2=t2), "roles": roles})


def test_startup_check_covers_the_escalation_entry():
    t2 = {**COMPAT, "model": "qwen3:4b", "secret_file": "/nonexistent/key"}
    cfg = ProvidersConfig.model_validate({**local_cfg(t2=t2), "roles": {"summariser": {"escalate": "t2"}}})
    reasons = Providers(cfg, env={}).startup_check(["summariser"]).reasons("summariser")
    assert len(reasons) == 1 and reasons[0].startswith("escalate t2: ")


def _bad_sentiment():
    return tool_reply("SentimentOut", {"label": "furious", "reason": "x"})


def _sdk(replies, entry, model):
    s = AsyncFakeSDK(replies)
    s.resolved = replace(Providers(ProvidersConfig.model_validate(local_cfg()), env={}).resolve("observer"),
                         entry_name=entry, model=model)
    return s


def test_observer_escalates_once_on_a_failed_validation_and_logs_it(caplog):
    caplog.set_level(logging.INFO)
    first, second = _sdk([_bad_sentiment()], "t2", "llama3.1:8b"), _sdk([tool_reply("SentimentOut", {"label": "calm", "reason": "ok"})], "t3", "gpt-oss:20b")
    booked = []
    spend = DaySpend(None, 1.0, applies=False)

    async def book(model, u):
        booked.append(model)
    spend.book = book
    m = CappedModel(first, {"sentiment": "p"}, escalate_sdk=second, spend=spend)
    obs = asyncio.run(m.ask("sentiment", "p", "hi", SentimentOut, 5))
    assert obs.error is None and obs.output.label == "calm" and len(first.calls) == len(second.calls) == 1
    assert second.calls[0]["model"] == "gpt-oss:20b"
    line = next(json.loads(r.message) for r in caplog.records if "llm_escalate" in r.message)
    assert line == {"event": "llm_escalate", "role": "observer", "observer": "sentiment", "from": "t2", "to": "t3",
                    "reason": "ValidationError"}
    assert booked == ["llama3.1:8b", "gpt-oss:20b"]


def test_observer_does_not_escalate_on_an_outage_or_when_none_is_set():
    from fake_claude import api_error
    first, second = _sdk([api_error()], "t2", "m"), _sdk([], "t3", "m3")
    obs = asyncio.run(ObserverModel(first, {"sentiment": "p"}, escalate_sdk=second).ask("sentiment", "p", "hi", SentimentOut, 5))
    assert obs.error == "APIConnectionError" and second.calls == []
    obs = asyncio.run(ObserverModel(_sdk([_bad_sentiment()], "t2", "m"), {"sentiment": "p"}).ask("sentiment", "p", "hi", SentimentOut, 5))
    assert obs.error == "ValidationError"



def _compat_sdk(srv, **entry):
    cfg = ProvidersConfig.model_validate(local_cfg(t1={**COMPAT, "base_url": srv.base_url, **entry}))
    return OpenAICompatSDK(replace(Providers(cfg, env={}).resolve("eval.judge"), retries=0, timeout_s=5.0))


def test_response_format_mode_sends_the_schema_not_the_tool_and_returns_a_tool_use():
    with FakeOpenAI([Text('{"verdict": "pass", "reason": "fine"}')]) as srv:
        sdk = _compat_sdk(srv, forced_tool_via="response_format", reasoning_effort="none")
        r = sdk.create(max_tokens=50, messages=HELLO, tools=[VERDICT], tool_choice={"type": "tool", "name": "Verdict"},
                       thinking={"type": "disabled"})
    body = srv.requests[0]
    assert "tools" not in body and "tool_choice" not in body and "thinking" not in body
    assert body["response_format"] == {"type": "json_schema", "json_schema": {"name": "Verdict", "schema": Verdict.model_json_schema()}}
    assert body["reasoning_effort"] == "none"
    [b] = r.content
    assert (b.type, b.name, b.input) == ("tool_use", "Verdict", {"verdict": "pass", "reason": "fine"}) and r.stop_reason == "tool_use"


def test_a_reply_that_is_not_json_is_a_judge_error_never_an_answer():
    with FakeOpenAI([Text("I think it passes.")]) as srv:
        client = ClaudeClient(10_000, sdk=_compat_sdk(srv, forced_tool_via="response_format"))
        with pytest.raises(JudgeError, match="does not match the schema"):
            ask_judge(client, "c1", "Verdict", Verdict, "grade this")


def test_entry_without_options_sends_none():
    with FakeOpenAI() as srv:
        sdk = _compat_sdk(srv)
        sdk.create(max_tokens=10, messages=HELLO, tools=[VERDICT], tool_choice={"type": "tool", "name": "Verdict"})
    assert "reasoning_effort" not in srv.requests[0] and srv.requests[0]["tool_choice"]["function"]["name"] == "Verdict"


OTHER = {"name": "Other", "description": "Other.", "input_schema": {"type": "object", "properties": {"n": {"type": "integer"}}}}


@pytest.mark.parametrize("reply,want", [
    ('{"tool": "Other", "input": {"n": 2}}', ("Other", {"n": 2})),
    ('{"tool": "Invented", "input": {"n": 2}}', (None, None)),  # a name outside the tools is never taken
    ('{"tool": "Other", "input": [2]}', ("Other", None)),
    ('{"n": 2}', (None, None)),
    ("not json", (None, None)),
])
def test_any_with_several_tools_goes_as_a_tagged_union_and_comes_back_as_that_tool(reply, want):
    """The studio assistant forces one of several tools (tool_choice any): each branch pairs a tool name with its arguments."""
    with FakeOpenAI([Text(reply)]) as srv:
        r = _compat_sdk(srv, forced_tool_via="response_format").create(
            max_tokens=10, messages=HELLO, tools=[VERDICT, OTHER], tool_choice={"type": "any"})
    fmt = srv.requests[0]["response_format"]["json_schema"]
    assert "tools" not in srv.requests[0] and fmt["name"] == "tool_call"
    assert [b["properties"]["tool"]["const"] for b in fmt["schema"]["anyOf"]] == ["Verdict", "Other"]
    assert fmt["schema"]["anyOf"][1]["properties"]["input"] == OTHER["input_schema"]
    [b] = r.content
    assert (b.type, b.name, b.input) == ("tool_use", *want)


def test_auto_mode_sends_the_one_tool_with_choice_auto():
    cfg = ProvidersConfig.model_validate({"default": "j", "providers": {"j": {"kind": "anthropic-login",
                                          "model": "claude-sonnet-5-5", "forced_tool_via": "auto"}}})
    inner = FakeSDK([tool_reply("Verdict", {"verdict": "pass", "reason": "x"})])
    sdk = factory.BoundSDK(inner, Providers(cfg, env={}).resolve("eval.judge"))
    sdk.messages.create(max_tokens=10, messages=HELLO, tools=[{**VERDICT, "name": "Other"}, VERDICT],
                        tool_choice={"type": "tool", "name": "Verdict"})
    assert inner.calls[0]["tool_choice"] == {"type": "auto"} and [t["name"] for t in inner.calls[0]["tools"]] == ["Verdict"]


def test_option_rules():
    with pytest.raises(ValueError, match="reasoning_effort is for the openai kinds"):
        ProvidersConfig.model_validate({"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "m",
                                                                            "reasoning_effort": "low"}}})
    with pytest.raises(ValueError, match="response_format is for openai-compatible"):
        ProvidersConfig.model_validate({"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "m",
                                                                            "forced_tool_via": "response_format"}}})



def test_a_free_entry_costs_zero_once_built_and_an_unknown_model_stays_unpriced():
    cfg = ProvidersConfig.model_validate(local_cfg(t9={**COMPAT, "model": "free-model-for-test"}))
    led = UsageLedger()
    led.record("observer", input=1000, output=1000, model="free-model-for-test")
    led.record("other", input=1, output=1, model="never-registered")
    with pytest.raises(KeyError):
        led.cost_usd("observer")
    factory.make_sdk("observer", registry=Providers(cfg, env={}), entry="t9")
    assert led.cost_usd("observer") == 0.0
    with pytest.raises(KeyError):
        led.cost_usd("other")


def test_the_observer_spend_cap_does_not_refuse_a_local_model():
    cfg = ProvidersConfig.model_validate(local_cfg(t8={**COMPAT, "model": "free-observer-model"}))
    factory.make_sdk("observer", registry=Providers(cfg, env={}), entry="t8")
    sdk = _sdk([tool_reply("SentimentOut", {"label": "calm", "reason": "ok"})] * 2, "t8", "free-observer-model")
    m = CappedModel(sdk, {"sentiment": "p"}, spend=DaySpend(None, 0.0, applies=False))
    m.model = "free-observer-model"
    for _ in range(2):
        assert asyncio.run(m.ask("sentiment", "p", "hi", SentimentOut, 5)).error is None


def test_span_tags_mark_a_free_model_zero_cost_for_langfuse_and_name_the_entry():
    from synapse.providers.registry import span_tags
    local = Providers(load_config(env={"SYNAPSE_MODEL_PROFILE": "local"}), env={}).resolve("summariser")
    tags = span_tags(local)
    assert tags["synapse.provider"] == "ollama-t1" and tags["synapse.data_leaves_machine"] is False
    assert json.loads(tags["langfuse.observation.cost_details"]) == {"input": 0, "output": 0, "total": 0}
    cloud = span_tags(Providers(load_config(env={}), env={}).resolve("summariser"))
    assert "langfuse.observation.cost_details" not in cloud and cloud["synapse.data_leaves_machine"] is True
    assert span_tags(None) == {}



def test_cloud_judge_is_one_tier_above_the_agents_and_the_loop_can_build_its_client():
    cfg = load_config(env={})
    reg = Providers(cfg, env={})
    assert reg.resolve("voice").model == "claude-haiku-5-5" and reg.resolve("eval.judge").model == "claude-sonnet-5-5"
    assert reg.resolve("eval.judge").entry_name != reg.resolve("voice").entry_name
    assert reg._entry_problem("eval.judge", "claude-judge", egress=None) is None
    client = build_client(reg, "claude", 1000, judge_sdk=object())
    assert client.resolved.entry_name == "claude"


def test_the_gates_grade_the_subject_on_its_own_entry_not_the_judges(monkeypatch):
    """promote, gepa and the answers gate build this: a plain ClaudeClient would send the subject's turns to the judge."""
    import types
    from synapse.evals.regate import graded_client
    monkeypatch.delenv("SYNAPSE_MODEL_PROFILE", raising=False)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: types.SimpleNamespace(messages=object()))
    c = graded_client("lost_card", 1000)
    assert c.resolved.model == "claude-haiku-5-5" and c._judge.resolved.model == "claude-sonnet-5-5"
    assert graded_client(None, 1000).resolved.entry_name == "claude"


def test_local_judge_is_gpt_oss_on_its_own_entry():
    reg = Providers(load_config(env={"SYNAPSE_MODEL_PROFILE": "local"}), env={})
    assert reg.resolve("eval.judge").model == "gpt-oss:20b" and reg.resolve("voice").model == "llama3.1:8b"


def test_local_judge_offers_its_one_tool_with_choice_auto_never_a_response_format():
    """Ollama does not hold gpt-oss to a response_format schema (prose came back about 3 times in 10); offered as a tool it calls it."""
    reg = Providers(load_config(env={"SYNAPSE_MODEL_PROFILE": "local"}), env={})
    r = reg.resolve("eval.judge")
    assert (r.entry_name, r.forced_tool_via) == ("ollama-t3-judge", "auto")
    with FakeOpenAI([ToolCall("record_verdict", '{"verdict": "pass", "reason": "fine"}')]) as srv:
        sdk = factory.BoundSDK(OpenAICompatSDK(replace(r, base_url=srv.base_url, retries=0, timeout_s=5.0)), r)
        v = ask_judge(ClaudeClient(10_000, sdk=sdk), "c", "record_verdict", Verdict, "grade this")
    body = srv.requests[0]
    assert v.verdict == "pass" and "response_format" not in body and body["tool_choice"] == "auto"
    assert [t["function"]["name"] for t in body["tools"]] == ["record_verdict"]
