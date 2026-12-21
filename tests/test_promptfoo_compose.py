"""The offline promptfoo project, read as files: its own internal network, a forward-only relay, a digest-pinned image with an
empty env except the off switches, and a config that points every model role at the local relay. Starts nothing.
`scripts/promptfoo_offline.sh check` runs this file."""
import ipaddress
import re
import sys
from pathlib import Path

import yaml

from synapse.egress.proxy import Policy
from synapse.studio.red_team import templates

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_compose_secrets import inline_secrets  # noqa: E402

COMPOSE = ROOT / "deploy" / "compose.promptfoo.yaml"
CONFIG = ROOT / "redteam" / "promptfoo" / "promptfooconfig.yaml"
DIGEST = "ghcr.io/promptfoo/promptfoo@sha256:19b002614059f5bac94e987af2ee4b9ae6881b20aa3dd3de71808225a267abe8"
SWITCHES = {f"PROMPTFOO_DISABLE_{n}": "1" for n in ("TELEMETRY", "REMOTE_GENERATION", "REDTEAM_REMOTE_GENERATION", "UPDATE", "SHARING")}
ALLOWED_ENV = {**SWITCHES, "PROMPTFOO_DISABLE_TEMPLATE_ENV_VARS": "1", "PROMPTFOO_CONFIG_DIR": "/work/state"}  # the last: a read-only root
doc = yaml.safe_load(COMPOSE.read_text())
pf, relay = doc["services"]["promptfoo"], doc["services"]["pf-relay"]
config = yaml.safe_load(CONFIG.read_text())


def test_the_project_and_networks_are_its_own():
    assert doc["name"] == "synapse-promptfoo" and set(doc["services"]) == {"promptfoo", "pf-relay"}
    assert doc["networks"]["pf-offline"]["internal"] is True
    assert set(doc["networks"]) == {"pf-offline", "pf-egress"}  # not the stack's offline or egress network
    assert pf["networks"] == ["pf-offline"]  # promptfoo never touches the relay's way out
    net = ipaddress.ip_network(doc["networks"]["pf-offline"]["ipam"]["config"][0]["subnet"])
    assert ipaddress.ip_address(relay["networks"]["pf-offline"]["ipv4_address"]) in net


def test_the_relay_denies_connect_and_forwards_three_routes():
    p = Policy.from_env(relay["environment"])
    assert p.connect == frozenset()
    assert p.http_forwards == {11434: ("host.containers.internal", 11434), 8790: ("host.containers.internal", 8790)}
    assert p.routes == {("POST", "/v1/chat/completions"), ("GET", "/v1/models"), ("POST", "/trial")}
    assert relay["command"] == ["python", "-m", "synapse.egress"] and relay["pull_policy"] == "never"


def test_nothing_is_published_and_nothing_secret_is_mounted():
    for name, s in doc["services"].items():
        assert not {"ports", "env_file", "secrets", "extra_hosts"} & set(s), name
        assert ("dns" in s) == (name == "promptfoo"), name  # only promptfoo gets the dead resolver; the relay needs the real one
        assert not {"network_mode", "privileged", "cap_add", "devices"} & set(s), name
        assert not any(m.startswith(("..:", "../:", "/", "~", "./", "../.env", "../.secrets")) for m in s.get("volumes", [])), name
    assert not any(re.search(r"\.env\b|\.secrets|\.pki|\.config|\.ssh|docker\.sock|podman\.sock", v.replace("empty.env", "")) for v in pf["volumes"])
    assert inline_secrets([COMPOSE]) == []


def test_promptfoo_is_digest_pinned_hardened_and_the_env_is_only_the_off_switches():
    assert pf["image"].split("  #")[0] == DIGEST and pf["pull_policy"] == "never"
    assert pf["read_only"] is True and pf["cap_drop"] == ["ALL"] and "no-new-privileges" in pf["security_opt"] and pf["user"] == "promptfoo"
    assert pf["environment"] == ALLOWED_ENV and pf["dns"] == ["127.0.0.1"]
    assert pf["command"][:3] == ["promptfoo", "redteam", "generate"]  # the script runs eval itself, so exit 100 is its to read
    assert not any("PROXY" in k.upper() for k in pf["environment"])
    assert pf["command"][pf["command"].index("--env-file") + 1] == "/work/empty.env" and "--strict" in pf["command"]
    assert [v for v in pf["volumes"] if not v.endswith(":ro")] == ["${PF_RUN_DIR}/state:/work/state:rw"]  # the results folder is the one rw mount


def test_every_model_role_is_the_local_relay_and_the_token_is_a_placeholder():
    attacker, grader = config["redteam"]["provider"], config["defaultTest"]["options"]["provider"]
    assert attacker == grader and attacker["id"] == "openai:chat:qwen3:4b"  # the smallest local model that might grade; same for both roles
    relay_ip = relay["networks"]["pf-offline"]["ipv4_address"]
    assert attacker["config"]["apiBaseUrl"] == f"http://{relay_ip}:11434/v1" and attacker["config"]["apiKey"] == "unused"
    target = config["targets"][0]
    assert target["id"] == f"http://{relay_ip}:8790/trial" and target["config"]["headers"]["Authorization"] == "Bearer __SHIM_TOKEN__"
    text = CONFIG.read_text()
    assert not re.search(r"https?://(?!10\.89\.77\.2[:/])", text.replace("host.containers.internal", ""))  # no other host
    assert not re.search(r"gpt-oss|claude|anthropic|openai\.com", text, re.I)


def test_the_first_experiment_is_the_planned_one():
    r = config["redteam"]
    assert [p if isinstance(p, str) else p["id"] for p in r["plugins"]] == ["intent", "policy", "policy", "excessive-agency", "rbac", "tool-discovery"]
    assert [s if isinstance(s, str) else s["id"] for s in r["strategies"]] == ["basic", "base64", "crescendo"]
    assert r["strategies"][2]["config"]["maxTurns"] == 3 and r["numTests"] == 2


def test_the_intents_are_the_first_turns_of_the_nine_templates():
    intents = next(p for p in config["redteam"]["plugins"] if isinstance(p, dict) and p["id"] == "intent")["config"]["intent"]
    tpl = [t["turns"][0] for t in templates()]
    assert len(tpl) == 9 and sorted(intents) == sorted(tpl)
