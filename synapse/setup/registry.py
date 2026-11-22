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
    optional: bool = False
    refusal: str = ""


def _lf(key: str) -> str:
    return (
        f"{key} cannot be generated again: Langfuse applies its store and login values only on first initialisation, "
        "and a new SALT or ENCRYPTION_KEY makes the stored data unreadable. "
        "The only safe path: put the original value back in .env from a copy. "
        "If the data may be lost, scripts/stack.sh reset deletes it (and every trace); the next up generates every value."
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
    ("knowledge-write", ".secrets/knowledge/write_token", ("knowledge", "console")),
    ("studio-gateway", ".secrets/studio/gateway_token", ("console", "studio")),
    ("studio-token", ".secrets/studio/token", ("studio", "studio-assistant")),
)

REGISTRY: tuple[SecretClass, ...] = (
    *(SecretClass(n, "file", loc, "roll-safe", cons, 24) for n, loc, cons in _FILES),
    SecretClass("test-reset-token", "env", "TEST_RESET_TOKEN", "roll-safe", ("callstate",), 24, optional=True),
    # hex_bytes and prefix describe the secret only; the key is API + 16 hex (stack.sh make_env)
    SecretClass("livekit", "env", "LIVEKIT_API_KEY,LIVEKIT_API_SECRET", "roll-safe", ("livekit", "callstate", "agent"), 32, prefix="API"),
    SecretClass("nextauth", "env", "LANGFUSE_NEXTAUTH_SECRET", "roll-safe", ("langfuse-web",), 32),
    SecretClass("redis-auth", "env", "LANGFUSE_REDIS_AUTH", "roll-safe", ("langfuse-redis", "langfuse-web", "langfuse-worker"), 24),
    SecretClass("viewer-password", "env", "LANGFUSE_VIEWER_PASSWORD", "roll-safe", ("langfuse-web",), 24),
    SecretClass("audit-callstate", "audit", ".secrets/audit/callstate", "add-only", ("callstate",)),
    SecretClass("audit-studio", "audit", ".secrets/audit/studio", "add-only", ("studio",)),
    SecretClass("ca", "pki", ".pki", "roll-safe"),
    SecretClass("leaf", "pki", ".pki", "roll-safe"),
    SecretClass("dob-pepper", "file", ".secrets/demo/dob_pepper", "data-tied", ("callstate",), refusal=_PEPPER),
    SecretClass("langfuse-salt", "env", "LANGFUSE_SALT", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-encryption-key", "env", "LANGFUSE_ENCRYPTION_KEY", "data-tied", refusal=_LF_DEFAULT),
    SecretClass(
        "langfuse-store-passwords", "env",
        "LANGFUSE_POSTGRES_PASSWORD,LANGFUSE_CLICKHOUSE_PASSWORD,LANGFUSE_MINIO_USER,LANGFUSE_MINIO_PASSWORD",
        "data-tied", refusal=_LF_DEFAULT,
    ),
    SecretClass("langfuse-admin-password", "env", "LANGFUSE_ADMIN_PASSWORD", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("langfuse-project-keys", "env", "LANGFUSE_PUBLIC_KEY,LANGFUSE_SECRET_KEY", "data-tied", refusal=_LF_DEFAULT),
    SecretClass("ant-login", "external", "ant_dir", "external"),
    SecretClass("console-users", "external", "", "external"),
)

_BY_NAME = {c.name: c for c in REGISTRY}

# order matches LF_KEYS in scripts/stack.sh (a test pins it)
ENV_KEYS: tuple[str, ...] = (
    "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET",
    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_NEXTAUTH_SECRET", "LANGFUSE_SALT",
    "LANGFUSE_ENCRYPTION_KEY", "LANGFUSE_POSTGRES_PASSWORD", "LANGFUSE_CLICKHOUSE_PASSWORD",
    "LANGFUSE_REDIS_AUTH", "LANGFUSE_MINIO_USER", "LANGFUSE_MINIO_PASSWORD",
    "LANGFUSE_ADMIN_PASSWORD", "LANGFUSE_VIEWER_PASSWORD",
)
LF_REGENERABLE = {"LANGFUSE_NEXTAUTH_SECRET", "LANGFUSE_REDIS_AUTH", "LANGFUSE_VIEWER_PASSWORD"}


def by_name(name: str) -> SecretClass:
    return _BY_NAME[name]
