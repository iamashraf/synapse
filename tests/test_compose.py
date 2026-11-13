"""deploy/compose.yaml: the Langfuse services are pinned, offline, loopback-only, hardened and carry no default secret."""
import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
LF = ["langfuse-web", "langfuse-worker", "langfuse-postgres", "langfuse-clickhouse", "langfuse-redis", "langfuse-minio"]
STORES = ["langfuse-postgres", "langfuse-clickhouse", "langfuse-redis", "langfuse-minio"]
OFFICIAL_DEFAULTS = ["miniosecret", "myredissecret", "mysecret", "mysalt", "CHANGEME", "0" * 64, "postgres:postgres@"]
SECRET_KEYS = re.compile(r"(PASSWORD|SECRET|SALT|ENCRYPTION_KEY|REDIS_AUTH|_KEY_ID|SECRET_ACCESS_KEY|PUBLIC_KEY|SECRET_KEY|ROOT_USER)$")
RELAXED: dict[str, set[str]] = {}  # service -> settings relaxed; mirrors decision 0048, starts empty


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
    # no other service joins lfdata
    assert sorted(s for s, d in services().items() if "lfdata" in d.get("networks", [])) == sorted(LF)


def test_langfuse_hardened_except_recorded_relaxations():
    for s in LF:
        d, r = svc(s), RELAXED.get(s, set())
        if "read_only" not in r:
            assert d["read_only"] is True, s
        if "cap_drop" not in r:
            assert d["cap_drop"] == ["ALL"], s
        assert "no-new-privileges" in d["security_opt"] and "/tmp" in d["tmpfs"], s
        if "user" not in r and s not in ("langfuse-web", "langfuse-worker"):  # those two images set USER 1001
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


def test_every_secret_is_a_required_variable():
    bad = [(s, k) for s in LF for k, v in env(s).items()
           if SECRET_KEYS.search(k) and not re.fullmatch(r"\$\{[A-Z_]+:\?[^}]*\}", str(v))]
    assert bad == []  # this also rules out "postgres" or "clickhouse" as a password
    assert "${LANGFUSE_POSTGRES_PASSWORD:?" in env("langfuse-web")["DATABASE_URL"]
    assert "${LANGFUSE_REDIS_AUTH:?" in " ".join(svc("langfuse-redis")["command"])


def test_synapse_services_do_not_depend_on_langfuse():
    for s in ("callstate", "memory", "knowledge", "agent"):
        assert not set(svc(s).get("depends_on", {})) & set(LF)


def test_langfuse_apps_have_real_health_checks_and_worker_waits_for_web():
    for s in LF:
        assert svc(s)["healthcheck"]["test"], s
    assert svc("langfuse-worker")["depends_on"]["langfuse-web"] == {"condition": "service_healthy"}
    for s in STORES:
        assert svc("langfuse-web")["depends_on"][s] == {"condition": "service_healthy"}
