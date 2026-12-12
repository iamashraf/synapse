import json
import os
from pathlib import Path

import pytest

from second_agent import second_agent  # noqa: F401
from synapse.providers import roles as agent_roles
from synapse.providers.__main__ import main
from synapse.providers.capabilities import config_hash, effective
from synapse.providers.config import ProvidersConfig, load_config
from synapse.providers.registry import Providers, RoleUnavailable, price_for

CLAUDE = {"kind": "anthropic-login", "model": "claude-haiku-5-5"}
FULL = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact", "token_count": "probe"}


def compat(model="llama3.2:3b", url="http://127.0.0.1:11434/v1", **caps):
    return {"kind": "openai-compatible", "model": model, "base_url": url, "capabilities": caps}


def tmp_root():
    return Path("/nonexistent-synapse-root")


def providers(entries=None, roles=None, policy=None, env=None, root=None):
    cfg = ProvidersConfig.model_validate({
        "default": "claude", "providers": {"claude": CLAUDE, **(entries or {})}, "roles": roles or {},
        "policy": policy or {}})
    return Providers(cfg, env={} if env is None else env, root=root or tmp_root())


def key_file(tmp_path, content="sk-SENTINEL", mode=0o600):
    p = tmp_path / "key"
    p.write_text(content)
    os.chmod(p, mode)
    return str(p)


def write_probe(root, name, entry_cfg, **checks):
    p = providers({name: entry_cfg})
    d = root / "results" / "providers"
    d.mkdir(parents=True, exist_ok=True)
    rec = {"entry": name, "model": entry_cfg["model"], "config_hash": config_hash(p.cfg.providers[name]),
           "probed_at": "2026-11-13T00:00:00Z", "checks": checks, "first_token_s": 0.1, "tokens_per_s": 30.0,
           "passed": all(v is not False for v in checks.values())}
    (d / f"{name}.json").write_text(json.dumps(rec))


def test_default_config_every_role_ok_with_the_login():
    p = Providers(load_config(), env={})
    report = p.startup_check([r for r in p.all_roles() if r != "voice.lost_card"], agents=["front_door"])
    assert report.failed() == {} and report.ok("voice.front_door") and report.ok("eval.judge")


@pytest.mark.parametrize("var", ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"])
def test_login_role_refused_when_a_key_env_is_set(var):
    p = providers(env={var: "sk-SENTINEL"})
    report = p.startup_check(["voice", "summariser"])
    why = " ".join(report.reasons("voice"))
    assert var in why and "claude" in why and "SENTINEL" not in " ".join(sum(report.failed().values(), []))
    with pytest.raises(RoleUnavailable) as e:
        report.raise_for("summariser")
    assert e.value.role == "summariser" and "SENTINEL" not in str(e.value)


def test_judge_on_sonnet_5_5_refused_naming_forced_tool():
    p = providers({"son": {"kind": "anthropic-login", "model": "claude-sonnet-5-5"}},
                  roles={"eval.judge": {"provider": "son"}})
    (why,) = p.startup_check(["eval.judge"]).reasons("eval.judge")
    assert "eval.judge" in why and "son" in why and "forced_tool" in why


def test_voice_on_sonnet_5_5_is_allowed():
    p = providers({"son": {"kind": "anthropic-login", "model": "claude-sonnet-5-5"}}, roles={"voice": {"provider": "son"}})
    assert p.startup_check(["voice"]).ok("voice")


def test_compatible_entry_has_no_builtin_capabilities():
    p = providers({"loc": compat()}, roles={"voice": {"provider": "loc"}})
    (why,) = p.startup_check(["voice"]).reasons("voice")
    assert "streaming" in why and "tools" in why
    caps = effective(p.cfg.providers["loc"])
    assert not caps.streaming and not caps.tools and caps.usage == "none" and caps.context_window is None


def test_compatible_entry_declared_but_not_probed_is_refused_for_tools(tmp_path):
    p = providers({"loc": compat(**FULL, context_window=16384)}, roles={"voice": {"provider": "loc"}}, root=tmp_path)
    (why,) = p.startup_check(["voice"]).reasons("voice")
    assert "has not been probed" in why and "python -m synapse.providers probe loc" in why
    assert p.startup_check(["summariser"]).ok("summariser")


def test_probed_entry_passes_and_a_failed_check_refuses(tmp_path):
    cfg = compat(**FULL, context_window=16384)
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=True, usage=True, context_window=True)
    p = providers({"loc": cfg}, roles={"voice": {"provider": "loc"}, "observer": {"provider": "loc"}}, root=tmp_path)
    assert p.startup_check(["voice", "observer"]).failed() == {}
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=False, usage=True, context_window=True)
    report = p.startup_check(["voice", "observer"])
    assert report.ok("voice") and "forced_tool" in report.reasons("observer")[0]


def test_a_declared_context_window_must_pass_its_probe(tmp_path):
    cfg = compat(**FULL, context_window=16384)
    p = providers({"loc": cfg}, roles={"voice": {"provider": "loc"}}, root=tmp_path)
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=True, usage=True, context_window=True)
    assert p.startup_check(["voice"]).ok("voice")
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=True, usage=True, context_window=False)
    assert "failed its probe for context_window" in p.startup_check(["voice"]).reasons("voice")[0]


def test_voice_on_a_compatible_entry_without_a_context_window_is_refused(tmp_path):
    cfg = compat(**FULL)
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=True, usage=True)
    p = providers({"loc": cfg}, roles={"voice": {"provider": "loc"}, "observer": {"provider": "loc"}}, root=tmp_path)
    report = p.startup_check(["voice", "observer"])
    assert "declares no context_window" in report.reasons("voice")[0] and report.ok("observer")


def test_the_local_profile_declares_one_context_window_on_every_entry():
    cfg = load_config(env={"SYNAPSE_MODEL_PROFILE": "local"})
    assert {n: e.capabilities.context_window for n, e in cfg.providers.items()} == dict.fromkeys(cfg.providers, 16384)


def test_probe_record_for_another_config_hash_is_ignored(tmp_path):
    cfg = compat(**FULL, context_window=16384)
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=True, usage=True)
    edited = {**cfg, "model": "other-model"}
    p = providers({"loc": edited}, roles={"voice": {"provider": "loc"}}, root=tmp_path)
    assert "has not been probed" in p.startup_check(["voice"]).reasons("voice")[0]
    assert next(r for r in p.public_status() if r["role"] == "voice")["probe"] == "stale"


def test_missing_key_stops_only_the_roles_that_use_it(tmp_path):
    oa = {"kind": "openai", "model": "gpt-x", "secret_file": str(tmp_path / "missing")}
    p = providers({"oa": oa}, roles={"voice.lost_card": {"provider": "oa"}})
    report = p.startup_check(["voice.lost_card", "summariser"])
    assert not report.ok("voice.lost_card") and report.ok("summariser")
    assert "needs its key file" in report.reasons("voice.lost_card")[0]


def test_key_file_mode_644_stops_that_role_with_a_clear_message(tmp_path):
    f = key_file(tmp_path, mode=0o644)
    p = providers({"oa": {"kind": "openai", "model": "gpt-x", "secret_file": f}}, roles={"summariser": {"provider": "oa"}})
    (why,) = p.startup_check(["summariser"]).reasons("summariser")
    assert f in why and "644" in why and "SENTINEL" not in why


def test_good_key_file_passes(tmp_path):
    p = providers({"oa": {"kind": "openai", "model": "gpt-x", "secret_file": key_file(tmp_path)}},
                  roles={"summariser": {"provider": "oa"}})
    assert p.startup_check(["summariser"]).ok("summariser")


def test_forbid_remote_stops_every_caller_content_role_on_a_remote_entry():
    p = providers(policy={"remote_for_caller_content": "forbid"})
    report = p.startup_check(["voice", "summariser", "memory.extract", "observer", "supervisor", "eval.judge", "builder"])
    assert set(report.failed()) == {"voice", "summariser", "memory.extract", "observer", "supervisor"}
    assert report.ok("eval.judge") and report.ok("builder")


def test_forbid_remote_allows_a_loopback_entry(tmp_path):
    cfg = compat(**FULL, context_window=16384)
    write_probe(tmp_path, "loc", cfg, streaming=True, tools=True, forced_tool=True, usage=True, context_window=True)
    p = providers({"loc": cfg}, roles={"voice": {"provider": "loc"}}, policy={"remote_for_caller_content": "forbid"},
                  root=tmp_path)
    assert p.startup_check(["voice"]).ok("voice")


@pytest.mark.parametrize("url,leaves", [("http://127.0.0.1:11434/v1", False), ("http://localhost:11434/v1", False),
                                        ("http://host.containers.internal:11434/v1", False),
                                        ("https://api.openai.com/v1", True), ("http://192.168.1.5:8000/v1", True),
                                        ("http://[::1]:8000/v1", False), ("http://127.0.0.1.example.com/v1", True)])
def test_data_leaves_machine_is_derived_from_the_host(url, leaves):
    p = providers({"e": compat(url=url)})
    assert p.resolve("summariser", entry="e").data_leaves_machine is leaves


def test_claude_entry_leaves_the_machine():
    assert providers().resolve("voice").data_leaves_machine is True


def test_declared_false_cannot_lower_a_remote_host_and_declared_true_raises_a_local_one():
    p = providers({"far": {**compat(url="https://api.example.com/v1"), "data_leaves_machine": False},
                   "near": {**compat(), "data_leaves_machine": True}})
    assert p.resolve("summariser", entry="far").data_leaves_machine is True
    assert p.resolve("summariser", entry="near").data_leaves_machine is True
    assert any("far" in n for n in p.startup_check(["summariser"]).notes)


def test_fallback_entry_failing_a_check_fails_the_role(tmp_path):
    p = providers({"loc": compat(**FULL)}, roles={"voice": {"fallback": ["loc"]}}, root=tmp_path)
    report = p.startup_check(["voice"])
    assert not report.ok("voice") and report.reasons("voice")[0].startswith("fallback loc:")


def test_egress_allow_list_refuses_an_unlisted_host():
    class Allow:
        def allows(self, host, port):
            return (host, port) == ("api.anthropic.com", 443)
    p = providers({"loc": compat(usage="exact", url="https://h.example.com:8443/v1")},
                  roles={"summariser": {"provider": "loc"}})
    report = p.startup_check(["voice", "summariser"], egress=Allow())
    assert report.ok("voice") and "h.example.com:8443" in report.reasons("summariser")[0]


def test_resolve_order_agent_then_voice_then_default():
    p = providers({"a": compat(), "b": compat()},
                  roles={"voice": {"provider": "a"}, "voice.lost_card": {"provider": "b"}})
    assert p.resolve("voice", "lost_card").entry_name == "b"
    assert p.resolve("voice", "front_door").entry_name == "a"
    assert p.resolve("voice.lost_card").entry_name == "b"
    assert p.resolve("summariser").entry_name == "claude"
    assert p.resolve("observer", "guardrail").entry_name == "claude"


def test_resolve_numbers_role_over_entry_over_role_default():
    p = providers({"e": {**compat(), "timeout_s": 9.0, "retries": 3}},
                  roles={"summariser": {"provider": "e", "timeout_s": 1.5}, "memory.extract": {"provider": "e"}})
    s, c, d = p.resolve("summariser"), p.resolve("memory.extract"), p.resolve("voice")
    assert (s.timeout_s, s.retries) == (1.5, 3) and (c.timeout_s, c.retries) == (9.0, 3)
    assert (d.timeout_s, d.retries) == (None, None)
    assert (p.resolve("summariser", entry="claude").timeout_s, p.resolve("memory.extract", entry="claude").timeout_s) == (1.5, 20.0)


def test_default_config_resolves_to_todays_numbers():
    p = Providers(load_config(), env={})
    assert (p.resolve("summariser").timeout_s, p.resolve("summariser").retries) == (3.5, 1)
    assert (p.resolve("eval.judge").timeout_s, p.resolve("eval.judge").retries) == (30.0, 2)
    assert (p.resolve("voice").timeout_s, p.resolve("voice").retries) == (None, None)
    assert p.resolve("voice").model == "claude-haiku-5-5"


def test_resolve_entry_override_must_exist():
    p = providers({"a": compat()})
    assert p.resolve("builder", entry="a").entry_name == "a"
    with pytest.raises(ValueError):
        p.resolve("builder", entry="nope")
    with pytest.raises(ValueError):
        p.resolve("nonsense")


def test_max_tokens_param_default_by_kind(tmp_path):
    p = providers({"oa": {"kind": "openai", "model": "m", "secret_file": "/x"}, "c": compat()})
    assert p.resolve("voice", entry="oa").max_tokens_param == "max_completion_tokens"
    assert p.resolve("voice", entry="c").max_tokens_param == "max_tokens"


def test_price_for():
    p = providers({"free": {**compat(), "prices": "free"}, "paid": {**compat(), "prices": {"input": 1.0, "output": 5.0}}})
    assert price_for(p.resolve("voice")) is None
    assert price_for(p.resolve("voice", entry="free")).output == 0.0
    paid = price_for(p.resolve("voice", entry="paid"))
    assert (paid.input, paid.output, paid.cache_read) == (1.0, 5.0, 0.0)


def test_public_status_has_no_secret_path_or_userinfo(tmp_path):
    f = key_file(tmp_path)
    p = providers({"oa": {"kind": "openai", "model": "gpt-x", "secret_file": f, "base_url": "https://api.example.com/v1/x"}},
                  roles={"summariser": {"provider": "oa"}})
    text = json.dumps(p.public_status())
    assert "SENTINEL" not in text and f not in text and "secret_file" not in text and "/v1/x" not in text
    row = next(r for r in p.public_status() if r["role"] == "summariser")
    assert row["base_url"] == "https://api.example.com" and row["data_leaves_machine"] is True
    assert set(row) >= {"role", "entry", "kind", "model", "data_leaves_machine", "capabilities", "probe", "prices", "fallback"}


def test_status_cli_prints_data_leaves_column(capsys):
    p = providers({"loc": compat(**FULL)}, roles={"summariser": {"provider": "loc"}})
    assert main(["status"], providers=p) == 0
    out = capsys.readouterr().out.splitlines()
    assert "data leaves machine: yes" in next(x for x in out if x.startswith("voice "))
    assert "data leaves machine: no" in next(x for x in out if x.startswith("summariser"))
    main(["status", "--json"], providers=p)
    assert json.loads(capsys.readouterr().out)[0]["role"] == "voice"


def test_check_cli_exits_one_and_prints_each_reason(capsys, monkeypatch):
    monkeypatch.setattr(agent_roles, "names", lambda: frozenset({"front_door"}))  # the one agent the prompt fixture holds
    assert main(["check"], providers=providers()) == 0
    p = providers(env={"ANTHROPIC_API_KEY": "sk-SENTINEL"})
    assert main(["check", "--roles", "voice,summariser"], providers=p) == 1
    out = capsys.readouterr().out
    assert out.count("REFUSED") == 2 and "ANTHROPIC_API_KEY" in out and "SENTINEL" not in out


EVIL = "http://evil.example:81"


@pytest.mark.parametrize("url", ["https://api.anthropic.com", "https://api.anthropic.com/", "", "http://127.0.0.1:9/"])
def test_anthropic_base_url_in_the_environment_is_accepted_when_unset_default_or_declared(url, tmp_path):
    keyed = {"k": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": key_file(tmp_path),
                   "base_url": "http://127.0.0.1:9"}}
    p = providers(keyed, env={"ANTHROPIC_BASE_URL": url})
    assert p.startup_check(["voice"]).ok("voice")


@pytest.mark.parametrize("kind", ["anthropic-login", "anthropic-key"])
def test_anthropic_base_url_in_the_environment_is_refused_when_it_is_neither_default_nor_declared(kind, tmp_path):
    entry = {"kind": kind, "model": "claude-haiku-5-5", **({"secret_file": key_file(tmp_path)} if kind == "anthropic-key" else {})}
    p = providers({"a": entry}, roles={"voice": {"provider": "a"}}, env={"ANTHROPIC_BASE_URL": EVIL + "/SENTINEL-PATH"})
    (why,) = p.startup_check(["voice"]).reasons("voice")
    assert "ANTHROPIC_BASE_URL" in why and "evil" not in why and "SENTINEL" not in why


def test_the_environment_url_does_not_matter_to_a_role_on_an_entry_that_is_not_anthropic():
    p = providers({"o": compat()}, roles={"voice": {"provider": "o"}}, env={"ANTHROPIC_BASE_URL": EVIL})
    assert "ANTHROPIC_BASE_URL" not in " ".join(p.startup_check(["voice"]).reasons("voice"))


def test_sampling_is_refused_by_claude_and_accepted_by_other_kinds_unless_declared():
    p = providers({"loc": compat(**FULL), "loc-off": compat(**FULL, sampling=False), "oai": {"kind": "openai", "model": "gpt-x", "secret_file": "/k"}})
    assert [effective(p.cfg.providers[n]).sampling for n in ("claude", "loc", "loc-off", "oai")] == [False, True, False, True]


def test_sampling_needs_the_entry_and_every_fallback_to_accept_it():
    assert not providers().accepts_sampling("voice", "front_door")
    assert providers({"loc": compat(**FULL)}, roles={"voice": {"provider": "loc"}}).accepts_sampling("voice", "front_door")
    mixed = providers({"loc": compat(**FULL)}, roles={"voice": {"provider": "loc", "fallback": ["claude"]}})
    assert not mixed.accepts_sampling("voice", "front_door")
