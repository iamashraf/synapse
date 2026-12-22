"""The provider config: a strict schema over deploy/providers.toml. Error messages name the file, the entry and the
field, never a value, so a key pasted into the file cannot reach a log."""
import hashlib
import ipaddress
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from synapse.providers.roles import role_names_valid
from synapse.providers.secrets import ConfigError  # noqa: F401  defined there so the secret reader imports the stdlib only

REPO_ROOT = Path(__file__).resolve().parents[2]
MAX_FILE_BYTES = 64 * 1024
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}")  # fullmatch: a trailing newline does not slip through
ENTRY_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
UNAVAILABLE_KIND = "unavailable"  # the budget-refusal kind when the ledger cannot be used: no budget may take the name
LOCAL_HOSTS = frozenset({"localhost", "host.containers.internal", "host.docker.internal"})
PROFILES = {"cloud": "providers.toml", "local": "providers.local.toml"}  # SYNAPSE_MODEL_PROFILE -> the file in deploy/
SECRET_FIELDS = frozenset({"api_key", "apikey", "key", "token", "password", "secret", "authorization",
                           "access_token", "auth_token", "bearer"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def http_url(v: str) -> str:
    try:
        u = urlsplit(v)
        u.port  # noqa: B018 - raises ValueError on a bad port
        bad = u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc or bool(u.query) \
            or bool(u.fragment) or any(c.isspace() or ord(c) < 32 for c in v)
    except ValueError:
        bad = True
    if bad:
        raise ValueError("must be an http or https URL with a host and no user info, query or fragment")
    return v


class Prices(_Strict):  # USD per million tokens
    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(0.0, ge=0)
    cache_write: float = Field(0.0, ge=0)


class CapabilitiesDecl(_Strict):  # None = not declared
    streaming: bool | None = None
    tools: bool | None = None
    forced_tool: bool | None = None
    usage: Literal["exact", "estimated", "none"] | None = None
    token_count: Literal["api", "probe", "none"] | None = None
    caching: Literal["ephemeral", "automatic", "none"] | None = None
    context_window: int | None = Field(None, ge=1_000, le=2_000_000)
    batch: bool | None = None  # Message Batches (capabilities.py)
    sampling: bool | None = None  # accepts temperature and top_p (capabilities.py)


class ProviderEntry(_Strict):
    kind: Literal["anthropic-login", "anthropic-key", "openai", "openai-compatible"]
    model: str
    base_url: str | None = None
    secret_file: str | None = None
    connect_timeout_s: float = Field(5.0, gt=0)
    timeout_s: float | None = Field(None, gt=0)
    retries: int | None = Field(None, ge=0, le=3)
    max_tokens_param: Literal["max_tokens", "max_completion_tokens"] | None = None
    capabilities: CapabilitiesDecl = CapabilitiesDecl()
    prices: Literal["builtin", "free"] | Prices = "builtin"
    data_leaves_machine: bool | None = None
    check_on_start: bool | None = None
    # Per-model request options, data not code. reasoning_effort is sent as-is ("none" turns qwen3 thinking off over /v1).
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    # How a forced tool (tool_choice type "tool") reaches the model: natively; "auto", the one tool offered with choice auto
    # (Claude models that refuse a forced choice); or "response_format", the tool's schema as a JSON-schema reply (Ollama /v1
    # has no tool_choice). The caller's own schema check is the guard in the last two.
    forced_tool_via: Literal["tool_choice", "auto", "response_format"] = "tool_choice"

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if not MODEL_ID.fullmatch(v):
            raise ValueError("not a model id (letters, digits and . _ : / @ -, 1 to 100 characters, no leading dash)")
        return v

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return v if v is None else http_url(v)

    @model_validator(mode="after")
    def _kind_rules(self) -> "ProviderEntry":
        k = self.kind
        if k == "anthropic-login" and (self.base_url or self.secret_file):
            raise ValueError("anthropic-login uses the login: base_url and secret_file are not allowed")
        if k in ("anthropic-key", "openai") and not self.secret_file:
            raise ValueError(f"{k} needs secret_file")
        if k == "openai-compatible" and not self.base_url:
            raise ValueError("openai-compatible needs base_url")
        if self.reasoning_effort and k.startswith("anthropic"):
            raise ValueError("reasoning_effort is for the openai kinds; Anthropic entries use the role's thinking and effort")
        if self.forced_tool_via == "response_format" and k != "openai-compatible":
            raise ValueError("forced_tool_via response_format is for openai-compatible entries")
        return self


class RoleBinding(_Strict):
    provider: str | None = None
    fallback: list[str] = Field([], max_length=3)
    escalate: str | None = None  # one retry on this entry after a failed validation; never for voice
    timeout_s: float | None = Field(None, gt=0)
    retries: int | None = Field(None, ge=0, le=3)
    thinking: Literal["default", "disabled"] = "default"  # Anthropic kinds only; "disabled" needs a model that accepts it
    effort: Literal["low", "medium", "high"] | None = None  # Anthropic kinds only
    # "history" adds a breakpoint on the last assistant message; "turns" (builder only) marks the newest message without a tool_result and the
    # request's last block; an entry that does not declare ephemeral caching caches nothing (factory._with_role_settings)
    caching: Literal["static", "history", "turns"] = "static"


class Speech(_Strict):
    """The text-to-speech service's model name and the voices calls are spoken in (a call takes one by its id). Not an LLM
    entry: the worker's speech cache and its synthesis requests read it (workers/fixed_audio.py). Each voice needs a recorded
    tts_down_<voice>.wav beside workers/audio/tts_down.wav."""
    model: str = "kokoro"
    voices: list[str] = Field(["af_heart", "am_liam"], min_length=1, max_length=8)

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if not MODEL_ID.fullmatch(v):
            raise ValueError("not a model id (letters, digits and . _ : / @ -, 1 to 100 characters, no leading dash)")
        return v

    @field_validator("voices")
    @classmethod
    def _voices(cls, v: list[str]) -> list[str]:
        if any(not ENTRY_NAME.fullmatch(x) for x in v) or len(set(v)) != len(v):
            raise ValueError("a voice name is letters, digits, _ and -, 1 to 40 characters, and none repeats")
        return v


class Policy(_Strict):
    remote_for_caller_content: Literal["allow", "forbid"] = "allow"
    profile: Literal["cloud", "local"] = "cloud"  # local: no entry may be Anthropic or leave this machine


class Budget(_Strict):
    """A money cap and the requests it counts. A request counts when every given selector matches: `mode`, `roles` (a role or
    its parent, so "observer" covers observer.sentiment; none listed is every role) and `cloud_only` (the data leaves this
    machine). Local models cost nothing and never match. A change of `cap_usd` is logged as a budget_changes row."""
    mode: Literal["live", "sandbox"] | None = None
    roles: list[str] = []
    cloud_only: bool = True
    cap_usd: float = Field(gt=0)
    period: Literal["lifetime", "day"] = "lifetime"  # day is a UTC day

    def matches(self, mode: str, role: str, cloud: bool | None) -> bool:
        """`cloud` None (a voice event does not say) matches either: a local model's cost is zero, so it adds nothing."""
        return ((self.mode is None or self.mode == mode)
                and (not self.roles or any(role == r or role.startswith(r + ".") for r in self.roles))
                and (not self.cloud_only or cloud is not False))


def is_local_host(host: str) -> bool:
    if host.lower() in LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def entry_is_local(e: ProviderEntry) -> bool:
    """Neither Anthropic nor OpenAI, a local host, and not declared as leaving the machine."""
    host = urlsplit(e.base_url).hostname if e.base_url else None
    return e.kind == "openai-compatible" and bool(host) and is_local_host(host) and e.data_leaves_machine is not True


class ProvidersConfig(_Strict):
    default: str
    providers: dict[str, ProviderEntry]
    roles: dict[str, RoleBinding] = {}
    policy: Policy = Policy()
    speech: Speech = Speech()
    budgets: dict[str, Budget] = {}

    @model_validator(mode="after")
    def _cross(self) -> "ProvidersConfig":
        for name in self.providers:
            if not ENTRY_NAME.fullmatch(name):
                raise ValueError("an entry name is letters, digits, _ and -, 1 to 40 characters")
        if self.default not in self.providers:
            raise ValueError("default names no entry in providers")
        for key, bud in self.budgets.items():
            if not ENTRY_NAME.fullmatch(key):
                raise ValueError("a budget name is letters, digits, _ and -, 1 to 40 characters")
            if key.strip().lower() == UNAVAILABLE_KIND:
                raise ValueError(f"a budget cannot be named {UNAVAILABLE_KIND}: the refusal metric uses it when the ledger is down")
            if bad := [r for r in bud.roles if not role_names_valid(r)]:
                raise ValueError(f"budgets.{key} names a role that is not known: {bad[0]}")
        for role, b in self.roles.items():
            if role == "eval.subject":
                raise ValueError("roles.eval.subject cannot be configured: the eval grades the model callers hear "
                                 "(set voice.<agent>)")
            if not role_names_valid(role):
                raise ValueError(f"roles.{role} is not a known role")
            for n in ([b.provider] if b.provider else []) + b.fallback:
                if n not in self.providers:
                    raise ValueError(f"roles.{role} names an entry that is not in providers")
            if (b.provider or self.default) in b.fallback or len(set(b.fallback)) != len(b.fallback):
                raise ValueError(f"roles.{role} fallback repeats the primary or an entry")
            if b.escalate is not None:
                if role == "voice" or role.startswith("voice."):
                    raise ValueError(f"roles.{role} cannot escalate: a voice turn never switches model mid-turn")
                if b.escalate not in self.providers or b.escalate == (b.provider or self.default):
                    raise ValueError(f"roles.{role} escalate names no other entry in providers")
        if self.policy.profile == "local":
            # every declared entry, bound or not: make_sdk(entry=...) and the host-run evals can pick any of them
            for name, e in self.providers.items():
                if not entry_is_local(e):
                    raise ValueError(f"policy profile local: entry {name} is Anthropic or leaves this machine; "
                                     f"the local profile allows only openai-compatible entries on this machine")
        return self


def model_profile(env: Mapping[str, str] = os.environ) -> str | None:
    """SYNAPSE_MODEL_PROFILE: unset or empty is None (no claim), else cloud or local; anything else stops the start."""
    v = env.get("SYNAPSE_MODEL_PROFILE") or None
    if v is not None and v not in PROFILES:
        raise ConfigError("SYNAPSE_MODEL_PROFILE must be unset, cloud or local")
    return v


def config_path(env: Mapping[str, str] = os.environ) -> Path:
    return Path(env.get("SYNAPSE_PROVIDERS_FILE") or REPO_ROOT / "deploy" / PROFILES[model_profile(env) or "cloud"])


def config_sha(env: Mapping[str, str] = os.environ) -> str | None:
    """sha256 of the config file in effect, so two services can show they read the same bytes; None when it cannot be read."""
    try:
        return hashlib.sha256(config_path(env).read_bytes()).hexdigest()
    except (OSError, ConfigError):
        return None


def load_config(path: Path | None = None, env: Mapping[str, str] = os.environ) -> ProvidersConfig:
    profile = model_profile(env)
    path = Path(path or config_path(env))
    cfg = read_validated(path, ProvidersConfig)
    if profile is not None and cfg.policy.profile != profile:
        # e.g. the profile says local but the file in effect is the image's cloud one: never run on it
        raise ConfigError(f"{path.name}: SYNAPSE_MODEL_PROFILE is {profile} but the file's policy profile is {cfg.policy.profile}")
    return cfg


def read_validated[M: BaseModel](path: Path, model: type[M]) -> M:
    """One TOML file against a strict model. Shared with deploy/grounding.toml: both are mode-600-secret-by-reference files."""
    name = path.name
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ConfigError(f"{name}: file is over {MAX_FILE_BYTES} bytes")
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{name}: cannot read the file") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{name}: not valid TOML ({e})") from None
    for entry, body in (raw.get("providers") or {}).items():
        for field in body if isinstance(body, dict) else ():
            if field.lower() in SECRET_FIELDS:
                raise ConfigError(f"{name}: providers.{entry}.{field}: a key is never written in this file; "
                                  f"put it in a mode-600 file and name it with secret_file")
    try:
        return model.model_validate(raw)
    except ValidationError as e:
        # loc and the library's own message only: include_input=False keeps every configured value out
        where = [f"{'.'.join(str(p) for p in x['loc']) or '(file)'}: {x['msg']}"
                 for x in e.errors(include_input=False, include_url=False)]
        raise ConfigError(f"{name}: " + "; ".join(where)) from None
