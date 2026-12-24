"""deploy/compose.yaml: the Langfuse services are pinned, offline, loopback-only, hardened and carry no default secret."""
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml
from scan_roots import DEPLOY, scan

ROOT = Path(__file__).resolve().parents[1]
LF = ["langfuse-web", "langfuse-worker", "langfuse-postgres", "langfuse-clickhouse", "langfuse-redis", "langfuse-minio"]
STORES = ["langfuse-postgres", "langfuse-clickhouse", "langfuse-redis", "langfuse-minio"]
OFFICIAL_DEFAULTS = ["miniosecret", "myredissecret", "mysecret", "mysalt", "CHANGEME", "0" * 64, "postgres:postgres@"]
SECRET_KEYS = re.compile(r"(PASSWORD|SECRET|SALT|ENCRYPTION_KEY|REDIS_AUTH|_KEY_ID|SECRET_ACCESS_KEY|PUBLIC_KEY|SECRET_KEY|ROOT_USER)$")
RELAXED: dict[str, set[str]] = {}


def services() -> dict:
    return yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["services"]


def svc(name: str) -> dict:
    return services()[name]


def env(name: str) -> dict:
    return svc(name).get("environment", {})


def manifest() -> dict:
    return tomllib.loads((ROOT / "deploy" / "manifest.toml").read_text())


def test_every_published_port_is_loopback():
    for name, d in services().items():
        for p in d.get("ports", []):
            assert str(p).startswith("127.0.0.1:"), f"{name}: {p}"


def test_only_langfuse_web_published_among_langfuse():
    assert [s for s in LF if svc(s).get("ports")] == ["langfuse-web"]
    assert svc("langfuse-web")["ports"] == ["127.0.0.1:3000:3000/tcp"]


def test_no_ai_gateway():
    assert not [s for s in services() if "gateway" in s]


def test_signup_is_disabled():
    assert env("langfuse-web")["AUTH_DISABLE_SIGNUP"] == "true"


def test_langfuse_networks():
    for s in STORES:
        assert svc(s)["networks"] == ["lfdata"]
    for s in ("langfuse-web", "langfuse-worker"):
        assert sorted(svc(s)["networks"]) == ["lfdata", "offline"]
    nets = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["networks"]
    assert nets["lfdata"] == {"internal": True}
    assert sorted(s for s, d in services().items() if "lfdata" in d.get("networks", [])) == sorted(LF)


def test_langfuse_hardened_except_recorded_relaxations():
    for s in LF:
        d, r = svc(s), RELAXED.get(s, set())
        if "read_only" not in r:
            assert d["read_only"] is True, s
        if "cap_drop" not in r:
            assert d["cap_drop"] == ["ALL"], s
        assert "no-new-privileges" in d["security_opt"] and "/tmp" in d["tmpfs"], s
        if "user" not in r and s not in ("langfuse-web", "langfuse-worker"):
            assert str(d.get("user", "")).split(":")[0] not in ("", "0", "root"), s


def test_langfuse_images_pinned_and_approved():
    refs = {i["ref"]: i["approved"] for i in manifest()["image"]}
    for s in LF:
        assert "@sha256:" in svc(s)["image"], s
        assert refs.get(svc(s)["image"]) is True, s


def test_telemetry_off():
    for s in ("langfuse-web", "langfuse-worker"):
        assert env(s)["TELEMETRY_ENABLED"] == "false" and env(s)["NEXT_TELEMETRY_DISABLED"] == "1"


def test_no_official_default_secret_remains():
    text = (ROOT / "deploy" / "compose.yaml").read_text()
    assert [d for d in OFFICIAL_DEFAULTS if d in text] == []


def test_every_credential_is_a_file_and_every_id_a_required_variable():
    bad = [(s, k) for s in LF for k, v in env(s).items()
           if SECRET_KEYS.search(k) and not re.fullmatch(r"\$\{[A-Z_]+:\?[^}]*\}", str(v))]
    assert bad == []
    assert [k for s in LF for k in env(s) if SECRET_KEYS.search(k) and not k.endswith(("_KEY_ID", "PUBLIC_KEY", "ROOT_USER"))] == []
    files = {k: v for s in LF for k, v in env(s).items() if k.endswith("_FILE")}
    assert files and all(v.startswith("/run/secrets/") for v in files.values())
    assert "DATABASE_URL" not in env("langfuse-web") and env("langfuse-web")["DATABASE_PASSWORD_FILE"] == "/run/secrets/langfuse_postgres_password"
    redis = " ".join(svc("langfuse-redis")["command"])
    assert "--requirepass" not in redis and "/run/secrets/langfuse_redis_auth" in redis


def test_synapse_services_do_not_depend_on_langfuse():
    for s in ("callstate", "memory", "knowledge", "agent"):
        assert not set(svc(s).get("depends_on", {})) & set(LF)


def probe(name: str) -> str:
    t = svc(name)["healthcheck"]["test"]
    return " ".join(t[1:])


def test_langfuse_apps_wait_for_their_stores_and_the_worker_for_web():
    assert svc("langfuse-worker")["depends_on"]["langfuse-web"] == {"condition": "service_healthy"}
    for s in ("langfuse-web", "langfuse-worker"):
        for st in STORES:
            assert svc(s)["depends_on"][st] == {"condition": "service_healthy"}, (s, st)


def test_health_checks_prove_what_their_names_say():
    assert "127.0.0.1:3000/api/public/health?failIfDatabaseUnavailable=true" in probe("langfuse-web")
    assert "os').hostname()+':3030/api/health')" in probe("langfuse-worker")
    assert svc("langfuse-redis")["healthcheck"]["test"][0] == "CMD-SHELL"
    assert probe("langfuse-redis") == 'REDISCLI_AUTH="$$(cat /run/secrets/langfuse_redis_auth)" redis-cli ping | grep -qx PONG'
    assert "-a" not in probe("langfuse-redis").split() and "environment" not in svc("langfuse-redis")
    assert "SELECT 1" in probe("langfuse-clickhouse") and "/ping" not in probe("langfuse-clickhouse")
    assert "--password" not in probe("langfuse-clickhouse")
    for s in LF:
        h = svc(s)["healthcheck"]
        assert h["timeout"] and h["retries"] and h["interval"], s


def test_langfuse_web_listens_on_every_address():
    assert env("langfuse-web")["HOSTNAME"] == "0.0.0.0"


def test_web_and_worker_run_as_the_images_non_root_user():
    for s in ("langfuse-web", "langfuse-worker"):
        assert "user" not in svc(s), s


def test_offline_is_internal_and_so_has_no_way_out():
    assert yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["networks"]["offline"] == {"internal": True}


def test_onboarding_is_off_and_every_langfuse_service_restarts():
    for s in ("langfuse-web", "langfuse-worker"):
        assert env(s)["LANGFUSE_DISABLE_SIGNUP_ONBOARDING"] == "true", s
    for s in LF:
        assert svc(s)["restart"] == "unless-stopped", s


def test_the_login_host_is_the_published_and_printed_host():
    from urllib.parse import urlparse
    url = urlparse(env("langfuse-web")["NEXTAUTH_URL"])
    assert url.hostname == "127.0.0.1" and url.port == 3000
    assert svc("langfuse-web")["ports"][0].startswith(f"{url.hostname}:{url.port}:")
    stack = (ROOT / "scripts" / "stack.sh").read_text()
    assert f"{url.scheme}://{url.hostname}:{url.port}/" in stack and "localhost:3000" not in stack
    assert env("langfuse-worker")["NEXTAUTH_URL"] == env("langfuse-web")["NEXTAUTH_URL"]


def test_tracing_env_on_the_tracing_services():
    for s in ("callstate", "memory", "agent", "knowledge"):
        e = env(s)
        assert e["LANGFUSE_HOST"] == "${STACK_LANGFUSE_HOST-http://langfuse-web:3000}"  # stack.sh empties it under STACK_LANGFUSE=0
        assert e["LANGFUSE_PUBLIC_KEY"].startswith("${LANGFUSE_PUBLIC_KEY:?") and e["LANGFUSE_SECRET_KEY_FILE"] == "/run/secrets/langfuse_secret_key"
        assert "LANGFUSE_SECRET_KEY" not in e and "langfuse_secret_key" in svc(s)["secrets"]
        assert "offline" in svc(s)["networks"]
    assert not any(k.startswith("OTEL_") for s in services().values() for k in s.get("environment", {}))
    assert all(not k.startswith("LANGFUSE_") for k in env("studio")) and "langfuse_secret_key" not in svc("studio")["secrets"]  # studio tracing is Task 6b's
    assert "LANGFUSE_HOST" not in env("tts")


def test_callstate_state_db_is_on_a_named_volume_and_the_root_stays_read_only():
    d = svc("callstate")
    assert d["read_only"] is True
    assert env("callstate")["STATE_DB"] == "/state/state.db"
    assert "callstate_state:/state" in d["volumes"]
    assert "callstate_state" in yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["volumes"]


def test_callstate_test_posture_defaults_to_off_and_the_token_is_never_written_here():
    e = env("callstate")
    assert e["SYNAPSE_TEST_POSTURE"] == "${SYNAPSE_TEST_POSTURE:-}"
    assert "TEST_RESET_TOKEN" not in e and "TEST_RESET_TOKEN_FILE" not in e and "test_reset_token" not in svc("callstate")["secrets"]
    test = yaml.safe_load((ROOT / "deploy" / "compose.test.yaml").read_text())["services"]
    assert test == {"callstate": {"environment": {"TEST_RESET_TOKEN_FILE": "/run/secrets/test_reset_token"}, "secrets": ["test_reset_token"]}}
    stack = (ROOT / "scripts" / "stack.sh").read_text()
    assert '[ "${SYNAPSE_TEST_POSTURE:-}" = 1 ] && set -- -f "$ROOT/deploy/compose.test.yaml" "$@"' in stack
    assert e["TEST_READ_DELAY"] == "${TEST_READ_DELAY:-}"
    assert not any("TEST_POSTURE" in str(s.get("environment", {})) for n, s in services().items() if n != "callstate")


def test_knowledge_answer_db_is_on_a_named_volume_and_the_root_stays_read_only():
    d = svc("knowledge")
    assert d["read_only"] is True and d["cap_drop"] == ["ALL"] and d["tmpfs"] == ["/tmp"] and d["security_opt"] == ["no-new-privileges"]
    assert env("knowledge")["KNOWLEDGE_DB"] == "/data/answers.db"
    assert "knowledge-data:/data" in d["volumes"]
    assert "knowledge-data" in yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["volumes"]


def test_image_creates_the_state_data_console_and_customer_folders_owned_by_the_app_user():
    assert re.search(r"mkdir -p /state /data /data/console /data/customer && chown app /state /data /data/console /data/customer", (ROOT / "deploy" / "synapse.Dockerfile").read_text())


def test_callstate_audit_volume_is_its_own_rw_named_volume_and_the_keys_mount_ro():
    vols = svc("callstate")["volumes"]
    assert "callstate-audit:/audit" in vols
    assert "callstate-audit" in yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["volumes"]
    assert [n for n, d in services().items() if n != "callstate" and any(str(v).startswith("callstate-audit:") for v in d.get("volumes", []))] == []
    keys = [v for v in vols if v.endswith(":/run/audit-keys:ro")]
    assert len(keys) == 1 and keys[0].startswith("../.secrets/audit/callstate:")
    assert env("callstate")["AUDIT_DIR"] == "/audit" and env("callstate")["AUDIT_KEY_DIR"] == "/run/audit-keys"
    assert svc("callstate")["read_only"] is True


def test_no_audit_key_value_is_in_compose():
    text = (ROOT / "deploy" / "compose.yaml").read_text()
    assert not re.search(r"(?i)audit[_-]?key[^\n]*[:=]\s*[0-9a-f]{32,}", text)


def test_only_callstate_console_and_studio_mount_flows_and_only_console_writes():
    """The studio reads flows/ for call targets only (a studio flow may call a flows/ flow)."""
    mounts = {n: [v for v in s.get("volumes", []) if "flows" in v.split(":")[0]] for n, s in services().items()}
    assert {n: m for n, m in mounts.items() if m} == {"callstate": ["flows:/flows:ro", "flows:/app/flows:ro"],
                                                      "console": ["flows:/app/flows"], "studio": ["flows:/app/flows:ro"]}
    assert env("callstate")["FLOWS_ROOT"] == "/flows"
    assert not any("FLOWS_ROOT" in env(n) for n in services() if n != "callstate")


def test_flows_is_a_named_volume_the_app_user_owns_and_stack_sh_seeds_once():
    """Runtime flow edits live in the volume, not the tracked tree; the image dir gives the volume app's ownership on first use."""
    assert "flows" in yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["volumes"]
    assert "chown app /app/flows" in (ROOT / "deploy" / "synapse.Dockerfile").read_text()
    stack = (ROOT / "scripts" / "stack.sh").read_text()
    assert stack.count("seed_flows_volume") == 2 and 'volume exists "${P}_flows" && return 0' in stack


def test_console_is_published_on_exactly_loopback_8900_and_only_on_the_callstate_network():
    d = svc("console")
    assert d["ports"] == ["127.0.0.1:8900:8900/tcp"]
    assert d["networks"] == svc("callstate")["networks"] == ["offline"]


def test_demo_flag_lives_in_compose_demo_yaml_only():
    assert "SYNAPSE_DEMO_SEED" not in (ROOT / "deploy" / "compose.yaml").read_text()
    demo = yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())["services"]
    assert {n for n, s in demo.items() if "SYNAPSE_DEMO_SEED" in s.get("environment", {})} == {"console", "callstate", "agent"}
    assert all(s["environment"]["SYNAPSE_DEMO_SEED"] == "1" for s in demo.values() if "SYNAPSE_DEMO_SEED" in s.get("environment", {}))


TOOLS_VARS = ("TOOLS_EXPORT", "CONSOLE_CONNECTORS_FILE")
EXPORT_DIR = "/var/lib/synapse/tools-export"
AUDIT_DIR = "/var/lib/synapse/tools-audit"
STACK_SH = ROOT / "scripts" / "stack.sh"


def demo_doc() -> dict:
    return yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())


def test_default_stack_sets_no_connector_variable_and_no_tools_volume():
    base = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())
    assert not [n for n, s in base["services"].items() for v in TOOLS_VARS if v in s.get("environment", {})]
    assert "tools-audit" not in base["volumes"] and "tools-audit" not in (ROOT / "deploy" / "compose.yaml").read_text()


def test_demo_overlay_sets_both_connector_variables_on_exactly_agent_console_and_callstate():
    demo = demo_doc()["services"]
    assert {n for n, s in demo.items() if any(v in s.get("environment", {}) for v in TOOLS_VARS)} == {"agent", "console", "callstate", "studio"}
    for n in ("agent", "console", "callstate"):
        assert all(v in demo[n]["environment"] for v in TOOLS_VARS), n
    assert demo["agent"]["environment"]["TOOLS_EXPORT"] == demo["console"]["environment"]["TOOLS_EXPORT"] == f"{EXPORT_DIR}/tools-export.json"
    assert demo["studio"]["environment"]["TOOLS_EXPORT"] == f"{EXPORT_DIR}/tools-export.json"
    assert "CONSOLE_CONNECTORS_FILE" not in demo["studio"]["environment"] and demo["studio"]["volumes"] == [f"tools-export:{EXPORT_DIR}:ro"]
    assert demo["agent"]["environment"]["CONSOLE_CONNECTORS_FILE"] == demo["console"]["environment"]["CONSOLE_CONNECTORS_FILE"]


def test_agent_reads_the_export_read_only_and_writes_the_audit_to_its_own_volume():
    d = demo_doc()
    vols = d["services"]["agent"]["volumes"]
    assert "../results/stack/connectors:/run/connectors:ro" in vols
    assert f"tools-audit:{AUDIT_DIR}" in vols and "tools-audit" in d["volumes"]
    assert f"tools-audit:{AUDIT_DIR}:ro" in d["services"]["console"]["volumes"]
    assert sorted(n for n, s in d["services"].items() if any(str(v).startswith("tools-audit:") for v in s.get("volumes", []))) == ["agent", "console"]


def test_demo_tools_chain_env_and_keys():
    d = demo_doc()["services"]
    assert not [n for n, s in d.items() if "TOOLS_AUDIT_JSONL" in s.get("environment", {})]
    for v in ("TOOLS_AUDIT_DIR", "TOOLS_AUDIT_KEY_DIR"):
        assert d["agent"]["environment"][v] == d["console"]["environment"][v]
    assert d["agent"]["environment"]["TOOLS_AUDIT_DIR"] == f"{AUDIT_DIR}/chain"
    assert d["agent"]["environment"]["TOOLS_AUDIT_KEY_DIR"] == "/run/tools-audit-keys"
    for n in ("agent", "console"):
        assert "../.secrets/audit/tools:/run/tools-audit-keys:ro" in d[n]["volumes"]
    assert ".secrets/audit/callstate" not in str(d["agent"]["volumes"]) + str(d["console"]["volumes"])


def test_the_audit_folder_is_owner_only_in_the_image_so_the_volume_is_too():
    text = (ROOT / "deploy" / "synapse.Dockerfile").read_text()
    assert re.search(rf"mkdir -p -m 700 {AUDIT_DIR} && chown app {AUDIT_DIR}", text)
    from synapse.workers.connector_tools import AUDIT_DEFAULT
    assert AUDIT_DEFAULT.startswith(AUDIT_DIR + "/")


def stack_fn(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{.*?^\}}", STACK_SH.read_text(), re.S | re.M).group(0)


def run_stack(tmp_path, script: str, demo: str | None, owner_file: bool) -> str:
    tmp_path = tmp_path / f"{owner_file}-{demo}"
    (tmp_path / "results/stack/connectors").mkdir(parents=True)
    if owner_file:
        (tmp_path / "results/stack/connectors/connectors.json").write_text('{"connectors": []}')
    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\necho "TOOLS_CONNECTORS_FILE=${TOOLS_CONNECTORS_FILE-unset}"\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "TOOLS_CONNECTORS_FILE": "stale"}
    env.pop("STACK_DEMO", None)
    if demo is not None:
        env["STACK_DEMO"] = demo
    body = f"ROOT={tmp_path} OUT={tmp_path}/results/stack ENV_FILE=/x\n{stack_fn('compose')}\n{stack_fn('connectors_line')}\n{script}"
    return subprocess.run(["bash", "-c", body], env=env, capture_output=True, text=True, check=True).stdout


def test_missing_owner_file_reads_not_yet_and_never_fail(tmp_path):
    out = run_stack(tmp_path, "connectors_line", "1", owner_file=False)
    assert "NOT YET" in out and "FAIL" not in out
    assert "connectors.json" in out


def test_present_owner_file_reads_ready(tmp_path):
    out = run_stack(tmp_path, "connectors_line", "1", owner_file=True)
    assert "NOT YET" not in out and "ready" in out


def test_connector_status_line_is_silent_outside_the_demo(tmp_path):
    assert run_stack(tmp_path, "connectors_line", None, owner_file=False) == ""


def test_compose_passes_the_connectors_file_only_in_the_demo_with_the_owner_file_present(tmp_path):
    assert "TOOLS_CONNECTORS_FILE=/run/connectors/connectors.json" in run_stack(tmp_path, "compose up", "1", owner_file=True)
    assert "TOOLS_CONNECTORS_FILE=unset" in run_stack(tmp_path, "compose up", "1", owner_file=False)
    assert "TOOLS_CONNECTORS_FILE=unset" in run_stack(tmp_path, "compose up", None, owner_file=True)


def test_demo_connectors_file_variable_is_empty_when_stack_sh_does_not_set_it():
    for n in ("agent", "console"):
        assert demo_doc()["services"][n]["environment"]["CONSOLE_CONNECTORS_FILE"] == "${TOOLS_CONNECTORS_FILE:-}"


def test_the_speech_settings_reach_the_containers_with_the_old_behaviour_as_default():
    s = services()
    assert s["tts"]["environment"]["TTS_STREAM"] == "${TTS_STREAM:-}"
    env = s["agent"]["environment"]
    assert env["SPEECH_VAD_SILENCE"] == "${SPEECH_VAD_SILENCE:-0.40}"
    assert env["SPEECH_EARLY_STT"] == "${SPEECH_EARLY_STT:-}"
    for name, default in {"SPEECH_ENDPOINTING": "fixed", "SPEECH_ENDPOINT_MIN": "0.3", "SPEECH_ENDPOINT_MAX": "2.5", "SPEECH_DIGIT_PACE": "0",
                          "SPEECH_DIGIT_MIN": "1.2", "SPEECH_DIGIT_MAX": "4.0", "SPEECH_DIGIT_WINDOW": "20",
                          "SPEECH_FILLER_VARIANTS": "1", "SPEECH_FILLER_DELAY": "0.6", "SPEECH_AWAY_TIMEOUT": "15"}.items():
        assert env[name] == f"${{{name}:-{default}}}"
    assert env["SPEECH_STREAM_TTS"] == "${SPEECH_STREAM_TTS:-}" and env["SPEECH_MIN_SENTENCE_LEN"] == "${SPEECH_MIN_SENTENCE_LEN:-}"
    assert env["SPEECH_FIRST_CHUNK_CHARS"] == "${SPEECH_FIRST_CHUNK_CHARS:-40}"
    assert env["SPEECH_VOICE"] == "${SPEECH_VOICE:-}"


A = "studio-assistant"
FORBIDDEN_NETS = {"lfdata"}


def test_assistant_hardening_and_no_port():
    d = svc(A)
    assert d["profiles"] == [A]
    assert d["read_only"] is True and d["cap_drop"] == ["ALL"] and d["security_opt"] == ["no-new-privileges"]
    assert d["pull_policy"] == "never" and "ports" not in d and "user" not in d


def test_assistant_not_on_bank_gateway_or_worker_networks():
    d = svc(A)
    assert set(d["networks"]) == {"offline", "egress"} and not set(d["networks"]) & FORBIDDEN_NETS
    assert "depends_on" not in d
    blob = yaml.safe_dump(d)
    for name in ("callstate", "memory", "livekit", "tts", "knowledge", "console", "CALLSTATE_URL", "MEMORY_URL", "LIVEKIT"):
        assert name not in blob, name


def test_assistant_has_no_signing_key_and_tracing_is_off():
    e = env(A)
    assert not [k for k in e if SECRET_KEYS.search(k)], e
    assert not [k for k in e if k.startswith("LANGFUSE")]
    assert "secrets" not in svc(A)


def mounts_claude(name: str) -> bool:
    return any(".config/anthropic" in str(v) for v in svc(name).get("volumes", []))


def test_only_the_worker_mounts_the_claude_login_and_the_assistant_mounts_only_its_own_key_file():
    assert [s for s in services() if mounts_claude(s)] == ["agent", "observer"]
    assert "${HOME}/.config/anthropic:/home/app/.config/anthropic:ro" in svc("observer")["volumes"]
    vols = svc(A)["volumes"]
    key = [v for v in vols if v.endswith(":/run/studio/anthropic_key:ro")]
    assert key and key[0].startswith("${STUDIO_ANTHROPIC_KEY_FILE:-/dev/null}")
    assert env(A)["STUDIO_ANTHROPIC_KEY_FILE"] == "/run/studio/anthropic_key"
    assert not svc(A)["volumes"] == svc("agent")["volumes"]


def test_the_assistant_mounts_no_providers_toml_and_no_anthropic_config_dir():
    vols = [str(v) for v in svc(A)["volumes"]]
    assert not [v for v in vols if "providers.toml" in v or ".config/anthropic" in v or "/deploy" in v], vols
    assert sorted(v.rsplit(":", 2)[1] for v in vols) == ["/run/studio/anthropic_key", "/run/studio/token", "/var/lib/usage"]  # the key, the studio token and the usage ledger
    assert all(v.endswith(":ro") for v in vols if v != "usage:/var/lib/usage")  # the ledger is the one writable volume


def test_the_studio_service_is_behind_the_profile_internal_only_and_hardened():
    d = svc("studio")
    assert d["profiles"] == [A] and d["networks"] == ["offline"] and "ports" not in d
    assert d["read_only"] is True and d["cap_drop"] == ["ALL"] and d["pull_policy"] == "never"
    assert d["command"] == ["python", "-m", "synapse.studio"] and "depends_on" not in d
    assert env("studio")["STUDIO_PORT"] == "8804" and env(A)["STUDIO_URL"] == "http://studio:8804"
    assert not [k for k in env("studio") if SECRET_KEYS.search(k)]
    assert any(v.startswith("../.secrets/audit/studio:") and v.endswith(":ro") for v in d["volumes"])


def test_gateway_token_is_mounted_into_console_and_studio_only():
    holders = sorted(n for n, d in services().items() if "studio_gateway_token" in d.get("secrets", []))
    assert holders == ["console", "studio"]
    assert "gateway_token" not in yaml.safe_dump(svc(A)) and "GATEWAY_TOKEN" not in yaml.safe_dump(svc(A))
    assert env("studio")["STUDIO_GATEWAY_TOKEN_FILE"] == "/run/secrets/studio_gateway_token"
    assert env("console")["CONSOLE_STUDIO_TOKEN_FILE"] == "/run/secrets/studio_gateway_token"
    assert env("console")["CONSOLE_STUDIO_URL"] == "http://studio:8804"
    assert env("studio")["STUDIO_SERVICE_TOKEN_FILE"] == "/run/studio/token"


def test_knowledge_read_token_is_mounted_into_knowledge_and_console_only():
    holders = sorted(n for n, d in services().items() if "knowledge_read_token" in d.get("secrets", []))
    assert holders == ["console", "knowledge"]
    assert "read_token" not in yaml.safe_dump({n: d for n, d in services().items() if n not in holders})
    assert env("knowledge")["KNOWLEDGE_READ_TOKEN_FILE"] == env("console")["CONSOLE_KNOWLEDGE_TOKEN_FILE"] == "/run/secrets/knowledge_read_token"
    assert env("console")["CONSOLE_KNOWLEDGE_URL"] == "http://knowledge:8802"
    top = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["secrets"]["knowledge_read_token"]
    assert top == {"file": "../.secrets/knowledge/read_token"}


def test_knowledge_write_token_is_its_own_secret_in_knowledge_and_console_only():
    holders = sorted(n for n, d in services().items() if "knowledge_write_token" in d.get("secrets", []))
    assert holders == ["console", "knowledge"]
    assert "write_token" not in yaml.safe_dump({n: d for n, d in services().items() if n not in holders})
    assert env("knowledge")["KNOWLEDGE_WRITE_TOKEN_FILE"] == env("console")["CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE"] == "/run/secrets/knowledge_write_token"
    top = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["secrets"]
    assert top["knowledge_write_token"] == {"file": "../.secrets/knowledge/write_token"} != top["knowledge_read_token"]
    assert services()["knowledge"]["volumes"].count("${KNOWLEDGE_CORPUS_DIR:-../results/stack/knowledge/docs}:/app/knowledge/docs:ro") == 1


def test_gateway_token_secret_is_the_git_ignored_secrets_file():
    top = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["secrets"]["studio_gateway_token"]
    assert top == {"file": "../.secrets/studio/gateway_token"}


def test_the_default_stack_has_no_studio_service():
    default = [n for n, d in services().items() if "profiles" not in d]
    assert "studio" not in default and A not in default


def test_the_fake_model_switch_is_not_in_the_default_definition():
    assert "STUDIO_ASSISTANT_FAKE_MODEL" not in (ROOT / "deploy" / "compose.yaml").read_text()

def test_the_agent_carries_flow_engine_as_a_strict_setting_with_tracing_off():
    env = services()["agent"]["environment"]
    assert env["FLOW_ENGINE"] == "${FLOW_ENGINE:-langgraph}"
    assert env["LANGSMITH_TRACING"] == "false" and env["LANGCHAIN_TRACING_V2"] == "false"


def test_the_app_image_installs_the_hash_locked_langgraph_set():
    text = (ROOT / "deploy" / "synapse.Dockerfile").read_text()
    assert "pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements-langgraph.lock" in text


def test_agent_mounts_only_the_tools_export_read_only_never_the_console_database():
    d = demo_doc()["services"]
    assert f"tools-export:{EXPORT_DIR}:ro" in d["agent"]["volumes"]
    assert [v for n in d for v in d[n].get("volumes", []) if str(v).startswith("tools-export:")].count(f"tools-export:{EXPORT_DIR}") == 1
    assert f"tools-export:{EXPORT_DIR}" in d["console"]["volumes"]
    assert not [v for v in d["agent"]["volumes"] if "console_data" in str(v) or "/data/console" in str(v)]
    assert "TOOLS_DB" not in str(d) and "tools-export" in demo_doc()["volumes"]
    base = (ROOT / "deploy" / "compose.yaml").read_text()
    assert "tools-export" not in base
    agent_base = yaml.safe_load(base)["services"]["agent"]
    assert not [v for v in agent_base.get("volumes", []) if "console" in str(v)]


def test_the_export_folder_exists_in_the_image_owned_by_app_so_the_console_can_write_the_volume():
    assert re.search(rf"mkdir -p {EXPORT_DIR} && chown app {EXPORT_DIR}", (ROOT / "deploy" / "synapse.Dockerfile").read_text())


DEMO_PEPPER_MOUNT = "../.secrets/demo/dob_pepper:/run/demo/dob_pepper:ro"


def test_demo_pepper_is_a_read_only_file_mount_on_callstate_only_and_never_in_the_base_stack():
    demo = demo_doc()["services"]
    assert demo["callstate"]["environment"]["DOB_PEPPER_FILE"] == "/run/demo/dob_pepper"
    assert [n for n, d in demo.items() if "dob_pepper" in str(d)] == ["callstate"]
    assert "pepper" not in (ROOT / "deploy" / "compose.yaml").read_text().lower()
    assert "dob_pepper" not in (ROOT / "deploy" / "compose.mtls.yaml").read_text()
    assert ".secrets/" in (ROOT / ".gitignore").read_text()


def test_stack_sh_makes_the_demo_pepper_only_in_the_demo_once_mode_600_and_prints_nothing(tmp_path):
    def run(demo):
        env = {**os.environ}
        env.pop("STACK_DEMO", None)
        if demo:
            env["STACK_DEMO"] = demo
        body = f"ROOT={tmp_path}\n{stack_fn('ensure_demo_pepper')}\nensure_demo_pepper"
        return subprocess.run(["bash", "-c", body], env=env, capture_output=True, text=True, check=True)
    f = tmp_path / ".secrets/demo/dob_pepper"
    assert run(None).stdout == "" and not f.exists() and run("0").stdout == "" and not f.exists()
    r = run("1")
    text = f.read_text().strip()
    assert (r.stdout, r.stderr) == ("", "") and len(text) == 64 and f.stat().st_mode & 0o777 == 0o600
    run("1")
    assert f.read_text().strip() == text
    assert (tmp_path / ".secrets/demo/voiceprint").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / ".secrets/demo/voiceprint-key").stat().st_mode & 0o777 == 0o700
    peer = tmp_path / ".secrets/demo/customer_peer_token"
    assert len(peer.read_text().strip()) == 48 and peer.stat().st_mode & 0o777 == 0o600 and peer.read_text() != f.read_text()
    assert "ensure_demo_pepper" in stack_fn("up") and "ensure_demo_pepper" in stack_fn("recreate")


def test_stack_sh_makes_the_tools_audit_key_only_in_the_demo():
    fn = stack_fn("ensure_tools_audit_key")
    assert 'audit_verify.py" keygen --key-dir "$ROOT/.secrets/audit/tools" --if-absent' in fn and 'STACK_DEMO:-0}" = 1' in fn
    assert "ensure_tools_audit_key" in stack_fn("up") and "ensure_tools_audit_key" in stack_fn("ensure_secrets") and "ensure_tools_audit_key" in stack_fn("recreate")


DEMO_VOICEPRINT_MOUNT = "../.secrets/demo/voiceprint:/run/demo/voiceprint"
DEMO_VOICEPRINT_KEY_MOUNT = "../.secrets/demo/voiceprint-key:/run/demo/voiceprint-key:ro"


def test_demo_voiceprint_store_is_writable_its_key_folder_read_only_on_callstate_only_and_enrolment_stays_off():
    demo = demo_doc()["services"]
    env = demo["callstate"]["environment"]
    assert (env["VOICEPRINT_SEED"], env["VOICEPRINT_KEY_FILE"]) == ("/run/demo/voiceprint/voiceprints.sealed", "/run/demo/voiceprint-key/key")
    vols = {v.split(":")[1]: v for v in demo["callstate"]["volumes"] if "voiceprint" in v}
    assert vols == {"/run/demo/voiceprint": DEMO_VOICEPRINT_MOUNT, "/run/demo/voiceprint-key": DEMO_VOICEPRINT_KEY_MOUNT}
    assert env["VOICEPRINT_KEY_FILE"].startswith("/run/demo/voiceprint-key/")
    assert [n for n, d in demo.items() if re.search(r"(\.secrets/demo|/run/demo)/voiceprint", str(d))] == ["callstate"]
    assert not [n for n, d in demo.items() if "SYNAPSE_VOICE_ENROL" in d.get("environment", {})]
    base = (ROOT / "deploy" / "compose.yaml").read_text()
    assert "VOICEPRINT_SEED" not in base and "VOICEPRINT_KEY_FILE" not in base and "secrets/demo/voiceprint" not in base


def test_callstate_reads_the_export_and_connectors_file_read_only_and_never_the_console_database():
    cs = demo_doc()["services"]["callstate"]
    agent = demo_doc()["services"]["agent"]
    assert cs["environment"]["TOOLS_EXPORT"] == agent["environment"]["TOOLS_EXPORT"]
    assert cs["environment"]["CONSOLE_CONNECTORS_FILE"] == agent["environment"]["CONSOLE_CONNECTORS_FILE"]
    assert sorted(cs["volumes"]) == sorted(["../results/stack/connectors:/run/connectors:ro", f"tools-export:{EXPORT_DIR}:ro", DEMO_PEPPER_MOUNT,
                                            DEMO_VOICEPRINT_MOUNT, DEMO_VOICEPRINT_KEY_MOUNT, PEER_TOKEN_MOUNT])
    assert sorted(v for v in cs["volumes"] if not str(v).endswith(":ro")) == sorted([DEMO_VOICEPRINT_MOUNT])
    assert "SEED_CREDENTIALS_FILE" not in cs["environment"] and "bank-seed" not in str(cs)  # the bank seeds from a one-shot container
    assert "console_data" not in str(cs) and "console.db" not in str(cs)


def test_console_writes_its_bootstrap_password_into_a_folder_only_it_mounts():
    demo = demo_doc()["services"]
    assert demo["console"]["environment"]["CONSOLE_BOOTSTRAP_FILE"] == "/run/demo/console-bootstrap/bootstrap.env"
    assert "../.secrets/seed/console-bootstrap:/run/demo/console-bootstrap" in demo["console"]["volumes"]
    assert [n for n, d in demo.items() if "console-bootstrap" in str(d)] == ["console"]


DEMO_LIMITS = {"customer": {"cpus": 0.25, "mem_limit": "256m"}, "tts": {"cpus": 2, "mem_limit": "8g"}, "langfuse-clickhouse": {"mem_limit": "2560m"},
               "demo-crm": {"cpus": 0.25, "mem_limit": "128m"}, "egress": {"cpus": 0.25, "mem_limit": "128m"},
               "retrieval-seed": {"cpus": 0.25, "mem_limit": "128m"}}


def test_demo_overlay_sets_exactly_the_three_resource_limits_on_customer_tts_and_clickhouse():
    demo = demo_doc()["services"]
    got = {n: {k: s[k] for k in ("cpus", "mem_limit") if k in s} for n, s in demo.items() if {"cpus", "mem_limit", "deploy"} & s.keys()}
    assert got == DEMO_LIMITS
    assert not [n for n, s in demo.items() if "deploy" in s]


def test_base_compose_keeps_its_own_limits():
    assert (svc("tts")["cpus"], svc("tts")["mem_limit"]) == (1, "2g")
    assert (svc("langfuse-clickhouse")["cpus"], svc("langfuse-clickhouse")["mem_limit"]) == (1, "1536m")


def overlays_setting_cpus(service: str) -> list[str]:
    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor("!", lambda loader, tag, node: None)
    overlays = [(f.name, yaml.load(f.read_text(), Loader)) for f in scan(DEPLOY, "compose.*.yaml", 10, recursive=False)]
    return [n for n, d in overlays if "cpus" in ((d.get("services") or {}).get(service) or {})]


def test_callstate_cpu_limit_is_two_cores_in_every_stack():
    # a caller turn waits for call-state's record read; at 0.5 its own health probe alone ran it out of quota
    assert svc("callstate")["cpus"] == 2
    assert not overlays_setting_cpus("callstate")


def test_the_langfuse_services_carry_the_langfuse_profile_and_nothing_else_does():
    assert all(svc(s)["profiles"] == ["langfuse"] for s in LF)
    over = yaml.safe_load((ROOT / "deploy" / "compose.mtls.yaml").read_text())["services"]
    assert over["langfuse-tls"]["profiles"] == ["langfuse"]  # it shares langfuse-web's network namespace
    assert [n for n, s in services().items() if "langfuse" in s.get("profiles", []) and n not in LF] == []


def test_agent_cpus_default_two_per_replica_and_env_tunable():
    assert svc("agent")["cpus"] == "${AGENT_CPUS:-2.0}" and svc("agent")["deploy"] == {"replicas": "${AGENT_REPLICAS:-5}"}
    assert not overlays_setting_cpus("agent")


def demo_customer() -> dict:
    return yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())["services"]["customer"]


def test_customer_service_is_demo_only_loopback_8901_and_hardened():
    assert "customer" not in services()
    d = demo_customer()
    assert d["ports"] == ["127.0.0.1:8901:8901/tcp"]
    assert d["networks"] == ["offline"] and d["read_only"] is True and d["cap_drop"] == ["ALL"]
    assert d["depends_on"] == {"callstate": {"condition": "service_healthy"}} and "healthcheck" in d


PEER_TOKEN_MOUNT = "../.secrets/demo/customer_peer_token:/run/demo/customer_peer_token:ro"


def test_customer_service_has_only_the_peer_token_and_no_provider_file():
    d = demo_customer()
    assert not d.get("secrets") and not d.get("env_file")
    assert set(d["environment"]) == {"CUSTOMER_CALLSTATE_URL", "CUSTOMER_ORIGIN", "CUSTOMER_WEB_DIR", "CUSTOMER_DATA_DIR", "CUSTOMER_INSECURE_LOOPBACK_COOKIES",
                                     "CUSTOMER_LISTEN_HOST", "CUSTOMER_DEMO_PHONE", "CUSTOMER_PEER_TOKEN_FILE", "CUSTOMER_SESSIONS_PER_MIN"}
    assert [v for v in d["volumes"] if "providers" in v or "secrets" in v or "keys" in v] == [PEER_TOKEN_MOUNT]


def test_the_peer_token_is_one_read_only_file_on_callstate_and_customer_only():
    demo = yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())["services"]
    assert [n for n, d in demo.items() if "customer_peer_token" in str(d)] == ["callstate", "customer"]
    for n in ("callstate", "customer"):
        assert demo[n]["environment"]["CUSTOMER_PEER_TOKEN_FILE"] == "/run/demo/customer_peer_token" and PEER_TOKEN_MOUNT in demo[n]["volumes"]
    assert "customer_peer_token" not in (ROOT / "deploy" / "compose.yaml").read_text()


def test_chat_verify_is_off_by_default_and_only_in_the_demo_file():
    base = (ROOT / "deploy" / "compose.yaml").read_text()
    assert not any(f in base for f in ("SYNAPSE_CHAT_VERIFY", "SYNAPSE_SIMULATOR", "CUSTOMER_DEMO_PHONE", "OTP_SENDER"))
    demo = yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())["services"]
    assert demo["callstate"]["environment"]["SYNAPSE_CHAT_VERIFY"] == "1" and demo["callstate"]["environment"]["SYNAPSE_SIMULATOR"] == "1"
    assert demo["agent"]["environment"]["SYNAPSE_CHAT_VERIFY"] == "1"
    assert demo["callstate"]["environment"]["OTP_SENDER"] == "demo_phone"
    assert demo["customer"]["environment"]["CUSTOMER_DEMO_PHONE"] == "1"


def effective_limits(tmp_path, demo: str, script: str | None = None) -> dict:
    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STACK_DEMO": demo}
    env.pop("STACK_MTLS", None)
    body = script or stack_fn("compose")
    args = subprocess.run(["bash", "-c", f"ROOT={ROOT} ENV_FILE=/x\n{body}\ncompose up"], env=env, capture_output=True, text=True, check=True).stdout.split()
    got: dict = {}
    for f in [a for a in args if a.endswith(".yaml")]:
        for name in ("tts", "langfuse-clickhouse"):
            got.setdefault(name, {}).update({k: v for k, v in yaml.safe_load(Path(f).read_text())["services"].get(name, {}).items() if k in ("cpus", "mem_limit")})
    return got


EFFECTIVE_DEMO = {"tts": {"cpus": 2, "mem_limit": "8g"}, "langfuse-clickhouse": {"cpus": 1, "mem_limit": "2560m"}}
EFFECTIVE_BASE = {"tts": {"cpus": 1, "mem_limit": "2g"}, "langfuse-clickhouse": {"cpus": 1, "mem_limit": "1536m"}}


def test_demo_on_the_effective_limits_are_the_demo_ones(tmp_path):
    assert effective_limits(tmp_path, "1") == EFFECTIVE_DEMO


def test_demo_off_the_effective_limits_are_the_base_ones(tmp_path):
    assert effective_limits(tmp_path, "0") == EFFECTIVE_BASE


def test_mutant_demo_overlay_before_the_base_restores_the_base_limits(tmp_path):
    swapped = stack_fn("compose").replace('-f "$ROOT/deploy/compose.yaml" "$@"', '"$@" -f "$ROOT/deploy/compose.yaml"')
    assert swapped != stack_fn("compose") and effective_limits(tmp_path, "1", swapped) == EFFECTIVE_BASE


def test_mutant_overlay_applied_when_demo_is_off_changes_the_limits(tmp_path):
    always = stack_fn("compose").replace('[ "${STACK_DEMO:-0}" = 1 ] && set', "true && set")
    assert always != stack_fn("compose") and effective_limits(tmp_path, "0", always) == EFFECTIVE_DEMO


def test_usage_summary_volume_is_shared_console_reads_only_agent_and_observer_write():
    demo = yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())
    assert "usage_summary" in demo["volumes"] and "USAGE_SUMMARY_FILE" not in (ROOT / "deploy" / "compose.yaml").read_text()
    mounts = {n: [v for v in s.get("volumes", []) if v.startswith("usage_summary:")] for n, s in demo["services"].items()}
    assert mounts["console"] == ["usage_summary:/data/usage:ro"]
    assert mounts["agent"] == mounts["observer"] == ["usage_summary:/data/usage"]
    assert {n for n, m in mounts.items() if m} == {"console", "agent", "observer"}
    paths = {demo["services"][n]["environment"]["USAGE_SUMMARY_FILE"] for n in ("console", "agent", "observer")}
    assert paths == {"/data/usage/usage.jsonl"}
    assert "/data/usage" in (ROOT / "deploy" / "synapse.Dockerfile").read_text()


def test_demo_overlay_leaves_hardening_untouched():
    demo = yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())["services"]
    for s in (v for n, v in demo.items() if n in services()):
        assert not {"ports", "user", "cap_drop", "cap_add", "read_only", "security_opt", "privileged"} & s.keys()


def test_demo_shares_one_retrieval_settings_file_between_console_and_knowledge():
    svc, path = demo_doc()["services"], "/data/retrieval/knowledge_settings.json"
    assert svc["console"]["environment"]["KNOWLEDGE_SETTINGS"] == svc["knowledge"]["environment"]["KNOWLEDGE_SETTINGS"] == path
    assert "retrieval_cfg:/data/retrieval" in svc["console"]["volumes"]
    assert "retrieval_cfg:/data/retrieval:ro" in svc["knowledge"]["volumes"]
    for s in ("console", "knowledge"):
        assert svc[s]["depends_on"]["retrieval-seed"] == {"condition": "service_completed_successfully"}
    assert "retrieval_cfg" in demo_doc()["volumes"] and "KNOWLEDGE_SETTINGS" not in (ROOT / "deploy" / "compose.yaml").read_text()
    assert re.search(r"mkdir -p /data/retrieval && chown app /data/retrieval", (ROOT / "deploy" / "synapse.Dockerfile").read_text())


def test_retrieval_seed_writes_valid_defaults_once_and_never_overwrites(tmp_path):
    import json
    import sys
    from synapse.knowledge.settings import RetrievalSettings, load_settings
    code = demo_doc()["services"]["retrieval-seed"]["command"][2].replace("/data/retrieval", str(tmp_path))
    f = tmp_path / "knowledge_settings.json"
    subprocess.run([sys.executable, "-c", code], check=True)
    assert load_settings(f) == {"general_help": RetrievalSettings(), "products_loans": RetrievalSettings()}
    assert json.loads(f.read_text())["general_help"] == {"top_k": 3, "temperature": None, "top_p": None}
    f.write_text('{"general_help": {"top_k": 5}}')
    subprocess.run([sys.executable, "-c", code], check=True)
    assert f.read_text() == '{"general_help": {"top_k": 5}}'


def test_every_worker_service_env_has_knowledge_url():
    workers = {n: s for n, s in services().items() if "WORKER_PORT" in s.get("environment", {})}
    assert "agent" in workers
    for n, s in workers.items():
        assert s["environment"].get("KNOWLEDGE_URL") == "http://knowledge:8802", n


def test_base_agent_has_mem_limit_2g_and_no_swap():
    agent = svc("agent")
    assert agent["mem_limit"] == "2g" and agent["memswap_limit"] == "2g"


def rendered_limits(tmp_path, demo: str, mtls: str) -> dict:
    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STACK_DEMO": demo, "STACK_MTLS": mtls, "STUDIO_USE_ANT_LOGIN": "1", "SYNAPSE_TEST_POSTURE": "1"}
    args = subprocess.run(["bash", "-c", f"ROOT={ROOT} ENV_FILE=/x\n{stack_fn('compose')}\ncompose up"], env=env, capture_output=True, text=True, check=True).stdout.split()
    got: dict = {}
    for f in [a for a in args if a.endswith(".yaml")]:
        for name, s in yaml.safe_load(Path(f).read_text())["services"].items():
            got.setdefault(name, {}).update({k: v for k, v in s.items() if k in ("cpus", "mem_limit", "memswap_limit")})
    return got


def size(v: str) -> int:
    return int(v[:-1]) * {"m": 1, "g": 1024}[v[-1]]


@pytest.mark.parametrize("demo,mtls", [("0", "0"), ("0", "1"), ("1", "0"), ("1", "1")])
def test_every_rendered_service_has_a_memory_limit_and_swap_never_below_it(tmp_path, demo, mtls):
    got = rendered_limits(tmp_path, demo, mtls)
    assert not [n for n, s in got.items() if "mem_limit" not in s or "cpus" not in s]
    assert not [n for n, s in got.items() if "memswap_limit" in s and size(s["memswap_limit"]) < size(s["mem_limit"])]


VOICE_NO_SWAP = {("0", "livekit"), ("1", "livekit"), ("1", "tts"), ("0", "agent"), ("1", "agent"), ("0", "callstate"), ("1", "callstate")}


@pytest.mark.parametrize("demo,mtls", [("0", "0"), ("0", "1"), ("1", "0"), ("1", "1")])
def test_voice_path_has_no_swap_where_no_oom_is_recorded(tmp_path, demo, mtls):
    got = rendered_limits(tmp_path, demo, mtls)
    for d, n in VOICE_NO_SWAP:
        if d == demo:
            assert got[n]["memswap_limit"] == got[n]["mem_limit"], n
    if demo == "0":
        assert "memswap_limit" not in got["tts"]


def test_tls_sidecars_have_small_limits_without_swap():
    over = yaml.safe_load((ROOT / "deploy" / "compose.mtls.yaml").read_text())["services"]
    for n, mem, cpus in (("livekit-tls", "256m", 0.5), ("langfuse-tls", "256m", 0.5), ("grafana-tls", "128m", 0.5)):  # livekit-tls peaked at 126 of 128m; langfuse-tls was OOMKilled at 128m
        assert (over[n]["mem_limit"], over[n]["memswap_limit"], over[n]["cpus"]) == (mem, mem, cpus), n


def test_cpu_shares_put_the_voice_path_above_observability():
    base = {n: s.get("cpu_shares") for n, s in services().items()}
    over = yaml.safe_load((ROOT / "deploy" / "compose.mtls.yaml").read_text())["services"]
    mcp = yaml.safe_load((ROOT / "deploy" / "compose.mcp-apps.yaml").read_text())["services"]["mcp"]
    assert {n: base[n] for n in ("agent", "livekit", "callstate")} == {"agent": 2048, "livekit": 2048, "callstate": 2048}
    assert over["livekit-tls"]["cpu_shares"] == mcp["cpu_shares"] == 2048 and over["langfuse-tls"]["cpu_shares"] == 256
    low = ("langfuse-web", "langfuse-worker", "langfuse-clickhouse", "langfuse-postgres", "langfuse-minio", "langfuse-redis", "prometheus", "grafana", "otel-collector")
    assert {n: base[n] for n in low} == dict.fromkeys(low, 256)
    assert svc("agent")["mem_reservation"] == "1g" and svc("agent")["cpus"] == "${AGENT_CPUS:-2.0}"
    assert mcp["memswap_limit"] == "256m"  # the mcp-apps anchor sets mem_limit 256m


def test_agent_mounts_the_voiceprint_model_read_only_and_points_the_env_at_it():
    a = demo_doc()["services"]["agent"]
    path = a["environment"]["VOICEPRINT_MODEL"]
    assert f"../models/wespeaker-resnet34-lm.onnx:{path}:ro" in a["volumes"]
    assert not [v for n, s in demo_doc()["services"].items() if n != "agent" for v in s.get("volumes", []) if "wespeaker" in str(v)]


def test_callstate_knows_the_memory_service():
    assert env("callstate")["MEMORY_URL"] == "http://memory:8801"


def test_memory_runs_mem0_offline_with_its_own_folder_and_a_1g_cap():
    """Telemetry off and MEM0_DIR on the volume (both read at import), the embedder mounted read-only, no network."""
    m = svc("memory")
    assert m["mem_limit"] == "1g" and m["networks"] == ["offline"]
    assert env("memory")["MEM0_TELEMETRY"] == "False" and env("memory")["MEM0_DIR"] == "/data/mem0"
    assert env("memory")["HF_HUB_OFFLINE"] == "1" and env("memory")["MEMORY_MODEL_DIR"] == "/app/models/bge-small-en-v1.5"
    assert "../models/bge-small-en-v1.5:/app/models/bge-small-en-v1.5:ro" in m["volumes"]


def test_memory_job_token_is_a_file_secret_in_memory_and_agent_only():
    holders = sorted(n for n, d in services().items() if "memory_job_token" in d.get("secrets", []))
    assert holders == ["agent", "memory"]
    assert env("memory")["MEMORY_JOB_TOKEN_FILE"] == env("agent")["MEMORY_JOB_TOKEN_FILE"] == "/run/secrets/memory_job_token"
    assert not any("MEMORY_JOB_TOKEN" in env(n) for n in services())
    top = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["secrets"]["memory_job_token"]
    assert top == {"file": "${SECRETS_DIR:-../.secrets}/memory/job_token"}


CH_TTL_TABLES = {"query_log", "query_views_log", "query_metric_log", "error_log", "background_schedule_pool_log"}
CH_OFF_TABLES = {"query_thread_log", "trace_log", "text_log", "metric_log", "asynchronous_metric_log", "part_log", "processors_profile_log"}


def test_clickhouse_system_logs_keep_seven_days():
    import xml.etree.ElementTree as ET
    root = ET.parse(ROOT / "deploy" / "langfuse-clickhouse-system-log-ttl.xml").getroot()
    assert root.tag == "clickhouse" and {e.tag for e in root} == CH_TTL_TABLES | CH_OFF_TABLES | {"logger"} and len(root) == len(CH_TTL_TABLES | CH_OFF_TABLES) + 1
    for e in root:
        if e.tag in CH_OFF_TABLES:  # the self-logging tables that outgrew Langfuse's own data are switched off
            assert e.attrib == {"remove": "1"} and len(e) == 0, e.tag
        elif e.tag == "logger":
            assert e.find("level").text == "warning"
        else:
            assert [c.tag for c in e] == ["ttl"] and e.find("ttl").text == "event_date + INTERVAL 7 DAY DELETE", e.tag
    assert "./langfuse-clickhouse-system-log-ttl.xml:/etc/clickhouse-server/config.d/synapse-system-log-ttl.xml:ro" in svc("langfuse-clickhouse")["volumes"]
    assert svc("langfuse-clickhouse")["init"] is True  # reaps the healthcheck's zombie children
    assert svc("langfuse-clickhouse")["volumes"][:2] == ["langfuse_clickhouse_data:/var/lib/clickhouse", "langfuse_clickhouse_logs:/var/log/clickhouse-server"]


def test_stack_sh_remembers_the_mcp_and_ant_login_choices_and_refuses_mcp_without_mtls(tmp_path):
    def run(cmd, **env):
        base = {k: v for k, v in os.environ.items() if k not in ("STACK_MCP", "STUDIO_USE_ANT_LOGIN", "STACK_MTLS", "STACK_DEMO")}
        base["STACK_DEMO"] = "1"
        body = (f"set -eu\nOUT={tmp_path}\n{stack_fn('remember_choices')}\nremember_choices {cmd}\n"
                'echo "${STACK_MCP-unset} ${STUDIO_USE_ANT_LOGIN-unset}"')
        return subprocess.run(["sh", "-c", body], env={**base, **env}, capture_output=True, text=True)

    assert run("up").stdout == "unset unset\n"
    assert run("up", STACK_MCP="1", STUDIO_USE_ANT_LOGIN="1", STACK_MTLS="1").stdout == "1 1\n"
    assert run("up", STACK_MTLS="1").stdout == "1 1\n"  # a recreate from a bare shell keeps both
    assert run("up").stdout == "1 1\n"  # mTLS is remembered too, so the bare shell still has the MCP server
    gone = run("up", STACK_MTLS="0")
    assert gone.returncode == 1 and "STACK_MTLS=1" in gone.stderr  # never silently without the MCP server
    assert run("status").returncode == 0
    run("status", STACK_MCP="0")
    assert run("up", STACK_MTLS="1").stdout == "1 1\n"  # a read-only command records nothing
    assert run("up", STACK_MCP="0").stdout == "0 1\n" and run("up").stdout == "0 1\n"
    assert run("up", STACK_MCP="yes").returncode == 1
    bare = run("up", STACK_DEMO="0", STACK_MTLS="1")
    assert bare.returncode == 1 and "STACK_DEMO=1" in bare.stderr


def test_stack_sh_remembers_mtls_and_demo_so_a_bare_status_sees_them(tmp_path):
    def run(cmd, **env):
        base = {k: v for k, v in os.environ.items() if k not in ("STACK_MCP", "STUDIO_USE_ANT_LOGIN", "STACK_MTLS", "STACK_DEMO", "STACK_QUIC")}
        body = f"set -eu\nOUT={tmp_path}\n{stack_fn('remember_choices')}\nremember_choices {cmd}\necho \"${{STACK_MTLS-unset}} ${{STACK_DEMO-unset}}\""
        return subprocess.run(["sh", "-c", body], env={**base, **env}, capture_output=True, text=True)

    assert run("status", STACK_MTLS="1", STACK_DEMO="1").returncode == 0 and not list(tmp_path.glob("choice.*"))  # read-only records nothing
    assert run("up", STACK_MTLS="1", STACK_DEMO="1").stdout == "1 1\n"
    bare = run("status")
    assert bare.stdout == "1 1\n" and "STACK_MTLS=1 (remembered" in bare.stderr
    assert run("up", STACK_DEMO="0").stdout == "1 0\n" and run("logs").stdout == "1 0\n"
    assert run("up", STACK_MTLS="0").stdout == "0 0\n"
    assert run("up", STACK_MTLS="yes").returncode == 1 and run("up", STACK_DEMO="true").returncode == 1


def _bytes(v) -> int:
    m = re.fullmatch(r"(\d+)([kmg]?)", str(v).lower())
    return int(m[1]) * {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}[m[2]]


def test_demo_memory_never_below_base():
    base = services()
    demo = yaml.safe_load((ROOT / "deploy" / "compose.demo.yaml").read_text())["services"]
    for name, d in demo.items():
        for key in ("mem_limit", "memswap_limit"):
            if key in (d or {}) and key in base.get(name, {}):
                assert _bytes(d[key]) >= _bytes(base[name][key]), f"{name}.{key}"


def test_base_memory_holds_measured_peaks():
    # measured peak: agent job past 1g (cgroup OOM); knowledge's index build (545 MB) is gone, so it has no floor
    for name, floor in {"agent": "2g"}.items():
        assert _bytes(svc(name)["mem_limit"]) >= _bytes(floor), name


def test_langfuse_redis_has_a_maxmemory_below_its_cgroup_limit():
    cmd = " ".join(svc("langfuse-redis")["command"])
    assert "--maxmemory 144mb" in cmd and svc("langfuse-redis")["mem_limit"] == "192m"


LEDGER_USERS = ("agent", "observer", A)


def test_every_paid_model_service_shares_the_usage_ledger_volume_and_enforce_defaults_to_on():
    for name in LEDGER_USERS:
        assert env(name)["USAGE_DB"] == "/var/lib/usage/usage.db", name
        assert env(name)["SPEND_ENFORCE"] == "${SPEND_ENFORCE:-on}", name
        assert "usage:/var/lib/usage" in svc(name)["volumes"], name
    assert sorted([s for s in services() if any(str(v).startswith("usage:") for v in svc(s).get("volumes", []))]) == sorted(LEDGER_USERS)
    assert yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["volumes"]["usage"] in (None, {})  # a named volume, never a bind
    assert re.search(r"mkdir -p -m 700 /var/lib/usage && chown app /var/lib/usage", (ROOT / "deploy" / "synapse.Dockerfile").read_text())


def test_the_old_per_service_spend_caps_are_gone():
    text = (ROOT / "deploy" / "compose.yaml").read_text()
    for gone in ("STUDIO_SPEND_CAP_USD", "OBSERVER_SPEND_CAP_USD", "OBSERVER_SPEND_FILE", "observer-state"):
        assert gone not in text


# Health probes: a Python start costs about 120 ms of CPU, so a probe that starts Python every 5 s throttles a 0.25 cpu sidecar.
# Plain-HTTP probes use a raw-socket one-liner (python -I -S: no site, no urllib). A TLS probe needs ssl, so it runs every 15 s,
# unless its service gates a `depends_on: service_healthy` chain, where a longer interval would delay startup.
TLS_PROBE_EVERY_5S = {
    "console-tls": "gates nothing but follows console, kept at the console's cadence",
    "livekit-tls": "callstate and agent wait for it",
    "mcp": "mcp-apps overlay: the gateway of the app chain",
    "callstate": "the first service every other one waits for",
    "memory": "agent waits for it",
    "knowledge": "voice stack startup",
    "studio": "studio profile startup",
    "tts": "agent waits for it",
}


def _all_compose_services():
    loader = type("L", (yaml.SafeLoader,), {})
    loader.add_multi_constructor("!", lambda l, s, n: l.construct_sequence(n, deep=True) if isinstance(n, yaml.SequenceNode) else (
        l.construct_mapping(n, deep=True) if isinstance(n, yaml.MappingNode) else l.construct_scalar(n)))
    for f in sorted((ROOT / "deploy").glob("compose*.yaml")):
        for name, d in (yaml.load(f.read_text(), loader) or {}).get("services", {}).items():
            if "healthcheck" in d:
                yield f.name, name, d["healthcheck"]


def test_health_interval_is_30s_except_the_startup_gates():
    gates = {("compose.yaml", "livekit"), ("compose.yaml", "callstate"), ("compose.yaml", "memory"), ("compose.mtls.yaml", "livekit-tls")}
    seen = {(f, name) for f, name, _ in _all_compose_services()}
    assert gates <= seen, "a startup gate was not found among the compose health checks"
    for f, name, h in _all_compose_services():
        if (f, name) in gates:
            assert (h["interval"], h["retries"]) == ("5s", 5), (f, name)  # the first check runs at once; a failed one retries after the interval
        elif "interval" in h and not f.startswith("compose.mtls-proof") and f != "compose.promptfoo.yaml":
            assert h["interval"] == "30s", (f, name)


def test_python_health_probes_are_cheap_or_slow():
    seen = 0
    for f, name, h in _all_compose_services():
        cmd = " ".join(map(str, h["test"]))
        if "python" not in cmd:
            continue
        seen += 1
        assert "urllib" not in cmd, f"{f} {name}: urllib import costs a 120 ms start; use the raw-socket probe"
        if "-I -S -c" in cmd:
            continue
        assert "synapse.tls.probe" in cmd, f"{f} {name}: unknown python probe"
        seconds = int(str(h.get("interval", "5s")).rstrip("s"))  # an overlay without an interval inherits the base 5s
        assert seconds >= 15 or name in TLS_PROBE_EVERY_5S, f"{f} {name}: a TLS probe at {seconds}s throttles a small container"
    assert seen >= 25


def test_raw_socket_probe_passes_on_2xx_and_fails_on_anything_else():
    import http.server
    import socket
    import sys
    import threading
    probe = next(h["test"][-1] for f, n, h in _all_compose_services() if f == "compose.yaml" and n == "callstate")

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/" else 404)
            self.end_headers()
        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def run(code: str) -> int:
        return subprocess.run([sys.executable, "-I", "-S", "-c", code], capture_output=True, timeout=20).returncode
    try:
        port = srv.server_address[1]
        assert run(probe.replace("8800", str(port))) == 0
        assert run(probe.replace("8800", str(port)).replace("GET /", "GET /missing")) == 1
    finally:
        srv.shutdown()
        srv.server_close()
    assert run(probe.replace("8800", str(port))) == 1  # nothing listens now
