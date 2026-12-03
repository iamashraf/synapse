"""Decision 0110 in the compose files: no credential inline in any environment, command, entrypoint, healthcheck or URL;
every file secret is one scripts/stack.sh ensure-secrets makes; every app service with a secret runs under
SYNAPSE_REQUIRE_SECRET_FILES=1; the build context and git never carry .secrets or .env."""
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_compose_secrets import _Loader, inline_secrets  # noqa: E402

COMPOSE = sorted((ROOT / "deploy").glob("compose*.yaml"))
STACK = (ROOT / "scripts/stack.sh").read_text()


def test_no_inline_credential_in_any_compose_file():
    assert inline_secrets(COMPOSE) == []


def test_the_check_finds_each_inline_form(tmp_path):
    f = tmp_path / "compose.yaml"
    f.write_text(yaml.safe_dump({"services": {"s": {
        "environment": {"DB_PASSWORD": "${DB_PASSWORD:?x}", "DATABASE_URL": "postgresql://u:${PW}@h/db", "LITERAL_TOKEN": "abc",
                        "OK_FILE": "/run/secrets/ok", "LIVEKIT_API_KEY": "${LIVEKIT_API_KEY}", "EMPTY_SECRET": ""},
        "command": ["redis-server", "--requirepass", "${REDIS_AUTH}"],
        "healthcheck": {"test": ["CMD-SHELL", "REDISCLI_AUTH=$$(cat /run/secrets/r) redis-cli ping"]}}}}))
    got = {(name, where) for _, _, name, where in inline_secrets([f])}
    assert got == {("DB_PASSWORD", "environment"), ("LITERAL_TOKEN", "environment"), ("DB_PASSWORD=${DB_PASSWORD}", "environment"),
                   ("DATABASE_URL", "url with a password"), ("REDIS_AUTH", "command"), ("-", "command carries a password")}


def _stack_files() -> set[str]:
    pairs = re.search(r'^SECRET_FILES="([^"]*)"', STACK, re.M).group(1).split()
    return {p.split("=", 1)[1] for p in pairs} - {"langfuse/viewer_password"} | {"livekit/keys"}  # the viewer password is host-only (seeded by SQL)


def test_every_compose_file_secret_under_secrets_dir_is_made_by_ensure_secrets():
    secrets = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["secrets"]
    under = {v["file"].split("}/", 1)[1] for v in secrets.values() if v["file"].startswith("${SECRETS_DIR")}
    assert under and under == _stack_files()
    used = {s for f in COMPOSE for d in (yaml.load(f.read_text(), Loader=_Loader).get("services") or {}).values() for s in d.get("secrets", [])}
    assert set(secrets) == used  # no declared secret is unused, none used undeclared


def test_every_app_service_with_a_secret_requires_secret_files():
    services = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"]
    app = {n: d for n, d in services.items() if d.get("image") == "localhost/synapse-app:latest" and d.get("secrets")}
    assert {"callstate", "memory", "agent", "console", "knowledge", "studio"} <= set(app)
    assert {n: d.get("environment", {}).get("SYNAPSE_REQUIRE_SECRET_FILES") for n, d in app.items()} == {n: "1" for n in app}


def test_build_context_and_git_never_carry_secrets():
    ignore = (ROOT / ".containerignore").read_text().split()
    assert ignore[0] == "*" and not [p for p in ignore if p.startswith("!") and (".secrets" in p or ".env" in p or "secrets" in p)]
    gi = (ROOT / ".gitignore").read_text().split()
    assert ".secrets/" in gi and ".env" in gi


def test_a_backup_script_must_leave_secrets_out():
    # the planned nightly backup (CC-11) is not built yet: whichever script it becomes must exclude .secrets (or encrypt it)
    for p in (ROOT / "scripts").glob("*backup*"):
        assert ".secrets" in p.read_text(), f"{p.name} must exclude .secrets or encrypt it (decision 0110)"


def test_an_env_file_on_a_service_with_credentials_is_refused(tmp_path):
    # mutation: env_file ../.env on callstate would hand it every .env line as an environment value
    d = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())
    d["services"]["callstate"]["env_file"] = ["../.env"]
    f = tmp_path / "compose.yaml"
    f.write_text(yaml.safe_dump(d))
    assert ("compose.yaml", "callstate", "env_file", "env_file on a service with credentials") in inline_secrets([f])


def test_a_url_with_an_empty_user_and_a_password_is_found(tmp_path):
    f = tmp_path / "compose.yaml"
    f.write_text(yaml.safe_dump({"services": {"s": {"environment": {"REDIS_URL": "redis://:pw@langfuse-redis:6379"},
                                                    "command": ["x", "redis://:pw@h:6379"]}}}))
    got = {(name, where) for _, _, name, where in inline_secrets([f])}
    assert got == {("REDIS_URL", "url with a password"), ("-", "command carries a password")}


def test_a_numeric_token_cap_is_not_a_secret_but_a_real_token_is(tmp_path):
    f = tmp_path / "compose.yaml"
    f.write_text(yaml.safe_dump({"services": {"s": {"environment": {
        "ASSISTANT_DAILY_TOKENS_PER_ADMIN": "2000000", "ASSISTANT_SESSION_TOKENS": "200000", "API_TOKEN": "abc123"}}}}))
    assert {n for _, _, n, _ in inline_secrets([f])} == {"API_TOKEN"}
