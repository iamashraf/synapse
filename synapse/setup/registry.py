from dataclasses import dataclass


@dataclass(frozen=True)
class SecretClass:
    name: str
    kind: str  # file | env | audit | pki | external
    location: str  # path relative to root, or env keys joined by ","
    safety: str  # roll-safe | data-tied | add-only | external
    consumers: tuple[str, ...] = ()
    hex_bytes: int = 0
    prefix: str = ""
    refusal: str = ""


def _lf(key: str) -> str:
    return (
        f"{key} cannot be generated again: Langfuse applies its store and login values only on first initialisation, "
        "and a new SALT or ENCRYPTION_KEY makes the stored data unreadable. "
        "The only safe path: put the original value back (its file under .secrets/, or its .env line for an id) from a copy. "
        "If the data may be lost, scripts/scratch_reset --langfuse deletes it (and every trace); the next up generates every value."
    )


_LF_DEFAULT = _lf("This value")
_PEPPER = (
    "dob-pepper cannot rotate: the demo customers' date-of-birth hashes are made from it on first start, "
    "so a new pepper breaks chat verification. The only way out is a reset of call-state's state volume, "
    "which deletes its state; the next start re-seeds with the new pepper."
)

_FILES = (
    ("staff-token", "results/stack/staff_token", ("callstate", "console", "memory", "observer")),
    ("knowledge-read", ".secrets/knowledge/read_token", ("knowledge", "console")),
    ("memory-job", ".secrets/memory/job_token", ("memory", "agent")),
    ("knowledge-write", ".secrets/knowledge/write_token", ("knowledge", "console")),
    ("studio-gateway", ".secrets/studio/gateway_token", ("console", "studio")),
    ("studio-token", ".secrets/studio/token", ("studio", "studio-assistant")),
)

REGISTRY: tuple[SecretClass, ...] = (
    *(SecretClass(n, "file", loc, "roll-safe", cons, 24) for n, loc, cons in _FILES),
    SecretClass("test-reset-token", "file", ".secrets/callstate/test_reset_token", "roll-safe", (), 24),
    # the callstate role's password lives in the database too: a new file alone locks call-state out until the bootstrap re-applies it
    SecretClass("callstate-pg", "file", ".secrets/callstate/pg_password", "data-tied", ("callstate-postgres", "callstate"), 24, refusal=(
        "callstate-pg is not rotated here: the role's password is stored in the database. Write the new file, run "
        "scripts/callstate_pg.sh bootstrap (it re-applies the password), then recreate callstate.")),
    # read once, at the first initialisation; pg_hba gives the superuser no TCP login, so no running service uses it
    SecretClass("callstate-pg-admin", "file", ".secrets/callstate/pg_admin_password", "roll-safe", (), 24),
    SecretClass("livekit", "file", ".secrets/livekit/api_secret", "roll-safe", ("livekit", "callstate", "agent"), 32),
    SecretClass("livekit-key-id", "env", "LIVEKIT_API_KEY", "roll-safe", ("livekit", "callstate", "agent"), prefix="API"),
    SecretClass("nextauth", "file", ".secrets/langfuse/nextauth_secret", "roll-safe", ("langfuse-web",), 32),
    SecretClass("redis-auth", "file", ".secrets/langfuse/redis_auth", "roll-safe", ("langfuse-redis", "langfuse-web", "langfuse-worker"), 24),
    SecretClass("viewer-password", "file", ".secrets/langfuse/viewer_password", "roll-safe", (), 24),
    SecretClass("audit-callstate", "audit", ".secrets/audit/callstate", "add-only", ("callstate",)),
    SecretClass("audit-studio", "audit", ".secrets/audit/studio", "add-only", ("studio",)),
    SecretClass("ca", "pki", ".pki", "roll-safe"),
    SecretClass("leaf", "pki", ".pki", "roll-safe"),
    SecretClass("dob-pepper", "file", ".secrets/demo/dob_pepper", "data-tied", ("callstate",), refusal=_PEPPER),
    SecretClass("langfuse-salt", "file", ".secrets/langfuse/salt", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-encryption-key", "file", ".secrets/langfuse/encryption_key", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-postgres-password", "file", ".secrets/langfuse/postgres_password", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-clickhouse-password", "file", ".secrets/langfuse/clickhouse_password", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-minio-password", "file", ".secrets/langfuse/minio_password", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-admin-password", "file", ".secrets/langfuse/admin_password", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-project-secret-key", "file", ".secrets/langfuse/secret_key", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-ids", "env", "LANGFUSE_PUBLIC_KEY,LANGFUSE_MINIO_USER", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("grafana-admin-password", "file", ".secrets/grafana/admin_password", "data-tied", ("grafana",), refusal=(
        "grafana-admin-password cannot be generated again: Grafana reads it only when grafana_data is first initialised, "
        "so a new file locks the admin out. Put the original back from a copy, or set the new one in the running Grafana with "
        "`grafana cli admin reset-admin-password`. If the data may be lost, remove the grafana_data volume; the next otel start applies the file.")),
    # the bearer token studio-assistant sends its Builder spans with; otel-collector's traces receiver (4319) requires it. No
    # consumers: a recreate without STACK_OTEL=1 would drop the telemetry overlay, so rotate prints the recreate to run
    SecretClass("otel-traces-token", "file", ".secrets/otel/traces_token", "roll-safe", (), 24),
    SecretClass("ant-login", "external", "ant_dir", "external"),
    SecretClass("console-users", "external", "", "external"),
)

_BY_NAME = {c.name: c for c in REGISTRY}

ENV_KEYS: tuple[str, ...] = ("LIVEKIT_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_MINIO_USER")
LF_REGENERABLE = {"LANGFUSE_NEXTAUTH_SECRET", "LANGFUSE_REDIS_AUTH", "LANGFUSE_VIEWER_PASSWORD"}


def by_name(name: str) -> SecretClass:
    return _BY_NAME[name]
