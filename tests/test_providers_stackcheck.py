"""The stack check: what the compose file must give the provider entries, and what the egress proxy must allow."""
import copy
import re
from pathlib import Path

import pytest
import yaml

from second_agent import second_agent  # noqa: F401
from synapse.providers.__main__ import main
from synapse.providers.config import ProvidersConfig, load_config
from synapse.providers.registry import Providers
from synapse.providers.config import Budget
from synapse.providers.stackcheck import EgressNeed, EgressView, check_stack, load_egress_view, required_egress

ROOT = Path(__file__).resolve().parents[1]
TOML = "/app/deploy/providers.toml"
RESULTS = "/app/results/providers"
KEY = "/run/keys/openai"


def compose_dict() -> dict:
    return yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())


def with_egress(c: dict, allow="api.anthropic.com:443", forward="") -> dict:
    c = copy.deepcopy(c)
    env = {"EGRESS_ALLOW": allow, **({"EGRESS_FORWARD": forward} if forward else {})}
    c["services"]["egress"] = {"image": "x", "environment": env}
    return c


def write(tmp_path, c: dict) -> Path:
    p = tmp_path / "compose.yaml"
    p.write_text(yaml.safe_dump(c))
    return p


def cfg(entries=None, roles=None, policy=None) -> ProvidersConfig:
    return ProvidersConfig.model_validate({"default": "claude", "providers": {
        "claude": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}, **(entries or {})},
        "roles": roles or {}, **({"policy": policy} if policy else {})})


OPENAI = {"openai-main": {"kind": "openai", "model": "gpt-5", "secret_file": KEY}}
OLLAMA = {"local": {"kind": "openai-compatible", "model": "llama3.2:3b", "base_url": "http://127.0.0.1:11434/v1",
                    "capabilities": {"streaming": True, "tools": True, "usage": "estimated", "context_window": 8192}}}


def problems(c, entries=None, roles=None, role_names=("voice",), tmp_path=None):
    return check_stack(cfg(entries, roles), write(tmp_path, c), list(role_names))


def test_remote_entry_needs_its_host_in_egress_allow(tmp_path):
    c = with_egress(compose_dict())
    c["services"]["agent"]["volumes"].append(f"/k:{KEY}:ro")
    out = problems(c, OPENAI, {"voice.lost_card": {"provider": "openai-main"}}, ["voice.lost_card"], tmp_path)
    [msg] = [m for m in out if "EGRESS_ALLOW" in m]
    assert "role voice.lost_card: entry openai-main needs api.openai.com:443 in EGRESS_ALLOW" in msg
    assert "owner approval required, nothing is added automatically" in msg


def test_default_config_needs_nothing_beyond_anthropic(tmp_path):
    assert problems(with_egress(compose_dict()), role_names=Providers(cfg()).all_roles(), tmp_path=tmp_path) == []
    assert problems(with_egress(compose_dict(), allow="example.com:443"), tmp_path=tmp_path) != []


def test_local_entry_needs_a_fixed_forward_and_the_message_gives_the_url_form(tmp_path):
    roles = {"voice": {"provider": "local"}}
    [msg] = problems(with_egress(compose_dict()), OLLAMA, roles, tmp_path=tmp_path)
    assert "11434=host.containers.internal:11434" in msg and "http://egress:11434/v1" in msg
    ok = with_egress(compose_dict(), forward="11434=host.containers.internal:11434")
    assert problems(ok, OLLAMA, roles, tmp_path=tmp_path) == []


def test_before_piece_6_egress_is_open_and_remote_hosts_pass(tmp_path):
    c = compose_dict()
    assert "egress" not in c["services"]
    assert load_egress_view(write(tmp_path, c)).open
    c["services"]["agent"]["volumes"].append(f"/k:{KEY}:ro")
    assert problems(c, OPENAI, {"voice": {"provider": "openai-main"}}, tmp_path=tmp_path) == []


def test_egress_view_reads_the_egress_service_env(tmp_path):
    v = load_egress_view(write(tmp_path, with_egress(compose_dict(), "a.com:443,b.com:8443", "11434=host.containers.internal:11434")))
    assert not v.open and v.allows("a.com", 443) and v.allows("b.com", 8443) and not v.allows("a.com", 80)
    assert v.forwards == {11434: ("host.containers.internal", 11434)}


def test_required_egress_forms():
    p = Providers(cfg({**OPENAI, **OLLAMA, "c2": {"kind": "openai-compatible", "model": "m", "base_url": "https://llm.example.com:8443/v1"}}))
    assert required_egress(p.resolve("voice", entry="claude")) == EgressNeed(allow="api.anthropic.com:443")
    assert required_egress(p.resolve("voice", entry="openai-main")) == EgressNeed(allow="api.openai.com:443")
    assert required_egress(p.resolve("voice", entry="c2")) == EgressNeed(allow="llm.example.com:8443")
    assert required_egress(p.resolve("voice", entry="local")) == EgressNeed(
        forward="11434=host.containers.internal:11434", url="http://egress:11434/v1")


def test_secret_file_must_be_mounted_into_the_service_that_runs_the_role(tmp_path):
    c = compose_dict()
    [msg] = problems(c, OPENAI, {"voice": {"provider": "openai-main"}}, tmp_path=tmp_path)
    assert KEY in msg and "agent" in msg and "mount" in msg
    c["services"]["agent"]["volumes"].append(f"/k:{KEY}:ro")
    assert problems(c, OPENAI, {"voice": {"provider": "openai-main"}}, tmp_path=tmp_path) == []


def test_secret_file_is_not_mounted_into_services_that_do_not_use_it(tmp_path):
    c = compose_dict()
    c["services"]["agent"]["volumes"].append(f"/k:{KEY}:ro")
    c["services"]["memory"]["volumes"].append(f"/k:{KEY}:ro")
    [msg] = problems(c, OPENAI, {"voice": {"provider": "openai-main"}}, tmp_path=tmp_path)
    assert "memory" in msg and KEY in msg


def mounts(service: dict) -> list[str]:
    return [v for v in service.get("volumes", []) if isinstance(v, str)]


def test_providers_toml_mounted_read_only_into_the_model_services_only():
    s = compose_dict()["services"]
    for name, d in s.items():
        has = [m for m in mounts(d) if m.split(":")[1:2] == [TOML] or m.split(":")[1:2] == [RESULTS]]
        if name in ("agent", "observer", "studio"):
            assert sorted(m.split(":")[1] for m in has) == sorted([RESULTS, TOML]), name
            assert all(m.endswith(":ro") for m in has), name
        else:
            assert not has, name


def test_missing_or_writable_mount_is_a_problem(tmp_path):
    c = compose_dict()
    c["services"]["agent"]["volumes"] = [v for v in c["services"]["agent"]["volumes"] if TOML not in v]
    assert any("providers.toml" in m for m in problems(c, tmp_path=tmp_path))
    c = compose_dict()
    c["services"]["agent"]["volumes"] = [v.removesuffix(":ro") if RESULTS in v else v for v in c["services"]["agent"]["volumes"]]
    assert any("results/providers" in m and "read-only" in m for m in problems(c, tmp_path=tmp_path))
    c = compose_dict()
    c["services"]["memory"]["volumes"].append(f"../deploy/providers.toml:{TOML}:ro")
    assert any("memory" in m and "providers.toml" in m for m in problems(c, tmp_path=tmp_path))


def test_ungated_override_env_is_not_in_compose():
    assert "SYNAPSE_UNGATED_AGENTS" not in (ROOT / "deploy" / "compose.yaml").read_text()


BAD_ENV = re.compile(r"OPENAI|ANTHROPIC|OLLAMA|(?<!LIVEKIT)_API_KEY$|AUTH_TOKEN")
SECRET_FILE_VAR = "STUDIO_ANTHROPIC_KEY_FILE"


def key_env_problems(services: dict) -> list[str]:
    out = []
    for name, d in services.items():
        env = d.get("environment", {})
        pairs = env.items() if isinstance(env, dict) else [(e.split("=")[0], e.partition("=")[2]) for e in env]
        for n, v in pairs:
            if not BAD_ENV.search(n):
                continue
            if n != SECRET_FILE_VAR:
                out.append(f"{name}: {n}")
            elif not str(v).startswith("/run/"):
                out.append(f"{name}: {n} value {v!r} is not under /run/")
    return out


def test_no_api_key_variable_in_any_compose_service():
    assert key_env_problems(compose_dict()["services"]) == []
    assert compose_dict()["services"]["studio-assistant"]["environment"][SECRET_FILE_VAR].startswith("/run/")


def test_key_env_check_rejects_mutants():
    def svc(env):
        c = compose_dict()["services"]
        c["studio-assistant"]["environment"] = {**c["studio-assistant"]["environment"], **env}
        return key_env_problems(c)

    assert svc({}) == []
    assert svc({"OTHER_ANTHROPIC_KEY_FILE": "/run/x"})
    assert svc({"OPENAI_API_KEY_FILE": "/run/x"})
    assert svc({SECRET_FILE_VAR: "/home/app/key"})
    assert svc({SECRET_FILE_VAR: "sk-ant-api03-abcdef"})
    assert svc({"ANTHROPIC_API_KEY": "sk-ant-api03-abcdef"})


def test_check_cli_exit_codes_and_messages(tmp_path, capsys, monkeypatch):
    assert main(["check", "--stack"]) == 0
    c = compose_dict()
    c["services"]["agent"]["volumes"] = [v for v in c["services"]["agent"]["volumes"] if TOML not in v]
    monkeypatch.setattr("synapse.providers.stackcheck.COMPOSE", write(tmp_path, c))
    capsys.readouterr()
    assert main(["check", "--stack"]) == 1
    assert "providers.toml" in capsys.readouterr().out


def test_stack_sh_runs_the_check_before_starting_containers():
    text = (ROOT / "scripts" / "stack.sh").read_text()
    check = text.index("-m synapse.providers check --stack")
    assert check < text.index("compose up -d $up_flags --wait")
    assert "EGRESS_ALLOW=" not in text


def test_studio_without_the_model_config_mount_is_a_problem(tmp_path):
    c = compose_dict()
    c["services"]["studio"]["volumes"] = [v for v in c["services"]["studio"]["volumes"] if TOML not in v]
    assert any("studio" in m and "providers.toml" in m for m in problems(c, tmp_path=tmp_path))


def budget_cfg():
    c = cfg()
    return c.model_copy(update={"budgets": {"dev": Budget(cap_usd=1)}})


def test_a_budget_needs_every_paid_service_on_one_named_ledger_volume(tmp_path):
    c = compose_dict()
    for name in ("agent", "observer", "studio-assistant"):
        c["services"][name]["environment"].pop("USAGE_DB")
    assert any("no USAGE_DB" in m for m in check_stack(budget_cfg(), write(tmp_path, c), ["voice"]))
    for name in ("agent", "observer", "studio-assistant"):
        c["services"][name]["environment"]["USAGE_DB"] = "/var/lib/usage/usage.db"
    assert not [m for m in check_stack(budget_cfg(), write(tmp_path, c), ["voice"]) if "USAGE_DB" in m or "ledger" in m]
    c["services"]["observer"]["volumes"] = [v for v in c["services"]["observer"]["volumes"] if not v.startswith("usage:")] + ["/host/usage:/var/lib/usage"]
    assert any("not on a named volume" in m for m in check_stack(budget_cfg(), write(tmp_path, c), ["voice"]))
    c["services"]["observer"]["volumes"][-1] = "other:/var/lib/usage"
    assert any("do not share" in m for m in check_stack(budget_cfg(), write(tmp_path, c), ["voice"]))


def test_the_real_compose_shows_its_ledger_volume_and_enforce_mode(capsys):
    from synapse.providers.stackcheck import ledger_status
    problems_, line = ledger_status()
    assert problems_ == []
    assert line == ("usage ledger: volume usage file /var/lib/usage/usage.db; SPEND_ENFORCE "
                    "agent=${SPEND_ENFORCE:-shadow}, observer=${SPEND_ENFORCE:-shadow}, studio-assistant=${SPEND_ENFORCE:-shadow}")
    assert main(["check", "--stack"]) == 0
    assert "usage ledger: volume usage" in capsys.readouterr().out
