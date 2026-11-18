"""The provider config: a strict schema over deploy/providers.toml. Error messages name the file, the entry and the
field, never a value, so a key pasted into the file cannot reach a log."""
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from synapse.providers.roles import role_names_valid

REPO_ROOT = Path(__file__).resolve().parents[2]
MAX_FILE_BYTES = 64 * 1024
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}")  # fullmatch: a trailing newline does not slip through
ENTRY_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
SECRET_FIELDS = frozenset({"api_key", "apikey", "key", "token", "password", "secret", "authorization",
                           "access_token", "auth_token", "bearer"})


class ConfigError(ValueError):
    """The message names the file, the entry and the field. It never holds a configured value."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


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

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if not MODEL_ID.fullmatch(v):
            raise ValueError("not a model id (letters, digits and . _ : / @ -, 1 to 100 characters, no leading dash)")
        return v

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is None:
            return v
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

    @model_validator(mode="after")
    def _kind_rules(self) -> "ProviderEntry":
        k = self.kind
        if k == "anthropic-login" and (self.base_url or self.secret_file):
            raise ValueError("anthropic-login uses the login: base_url and secret_file are not allowed")
        if k in ("anthropic-key", "openai") and not self.secret_file:
            raise ValueError(f"{k} needs secret_file")
        if k == "openai-compatible" and not self.base_url:
            raise ValueError("openai-compatible needs base_url")
        return self


class RoleBinding(_Strict):
    provider: str | None = None
    fallback: list[str] = Field([], max_length=3)
    timeout_s: float | None = Field(None, gt=0)
    retries: int | None = Field(None, ge=0, le=3)
    thinking: Literal["default", "disabled"] = "default"  # Anthropic kinds only; "disabled" needs a model that accepts it
    effort: Literal["low", "medium", "high"] | None = None  # Anthropic kinds only
    caching: bool | Literal["static"] = False  # prompt caching for the LLM the role builds


class Policy(_Strict):
    remote_for_caller_content: Literal["allow", "forbid"] = "allow"


class ProvidersConfig(_Strict):
    default: str
    providers: dict[str, ProviderEntry]
    roles: dict[str, RoleBinding] = {}
    policy: Policy = Policy()

    @model_validator(mode="after")
    def _cross(self) -> "ProvidersConfig":
        for name in self.providers:
            if not ENTRY_NAME.fullmatch(name):
                raise ValueError("an entry name is letters, digits, _ and -, 1 to 40 characters")
        if self.default not in self.providers:
            raise ValueError("default names no entry in providers")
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
        return self


def load_config(path: Path | None = None, env: Mapping[str, str] = os.environ) -> ProvidersConfig:
    path = Path(path or env.get("SYNAPSE_PROVIDERS_FILE") or REPO_ROOT / "deploy" / "providers.toml")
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
        return ProvidersConfig.model_validate(raw)
    except ValidationError as e:
        # loc and the library's own message only: include_input=False keeps every configured value out
        where = [f"{'.'.join(str(p) for p in x['loc']) or '(file)'}: {x['msg']}"
                 for x in e.errors(include_input=False, include_url=False)]
        raise ConfigError(f"{name}: " + "; ".join(where)) from None
