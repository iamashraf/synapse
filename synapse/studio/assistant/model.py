"""The assistant's model: the role `builder`. A non-Claude entry (the local profile) is used as configured,
like any other role's. A Claude entry uses the assistant's own key from a file: STUDIO_ANTHROPIC_KEY_FILE names a mode-600 file; unset,
unreadable or empty means no key, and every model call is refused (the service still starts). The key is read once, held only
in the SDK, and no log line ever carries it or the file's content. The spend cap is the [budgets.assistant] table of
providers.toml, charged in the usage ledger by the SDK itself (providers/factory.py): a refused call raises BudgetExceeded.
DEMO ONLY, opt-in: STUDIO_USE_ANT_LOGIN=1 (set by deploy/compose.studio-ant-login.yaml, which also mounts the host `ant` login
read-only) uses that login, the same kind the agents use, instead of a key file. Off by default; the spend cap and role stay."""
import logging
import os
from dataclasses import replace

from synapse.providers.capabilities import ASSISTANT_DEFAULT, ASSISTANT_MODELS
from synapse.studio.assistant.worker import ClaudeForced, ModelReply, NoKeyError

log = logging.getLogger("synapse.studio.assistant")
KEY_ENV = "STUDIO_ANTHROPIC_KEY_FILE"
LOGIN_FLAG = "STUDIO_USE_ANT_LOGIN"


class NoKey:
    """The model when no key is configured: it answers every call with an outage."""
    model = ASSISTANT_DEFAULT
    credential_kind = "none"

    def call(self, system, messages, tools, *, budget_tokens) -> ModelReply:
        raise NoKeyError("no key configured")


def _sdk(path: str):
    from synapse.providers import factory
    from synapse.providers.config import load_config
    from synapse.providers.registry import Providers, RoleUnavailable
    reg = Providers(load_config())
    r = replace(reg.resolve("builder", None), kind="anthropic-key", secret_file=path, entry_name="studio-assistant", base_url=None)
    reg.require_clean_anthropic_env(r)
    if r.model not in ASSISTANT_MODELS:
        raise ValueError("model not allowed")
    if problem := reg.resolved_problem("builder", r):
        raise RoleUnavailable("builder", [problem])
    return factory.build_for(reg, r)


def _sdk_login(_path=None):
    from synapse.providers import factory
    from synapse.providers.config import load_config
    from synapse.providers.registry import LOGIN_ENV, Providers, RoleUnavailable
    if any(v in os.environ for v in LOGIN_ENV):
        raise ValueError("a key variable is set beside the login")
    reg = Providers(load_config())
    r = replace(reg.resolve("builder", None), kind="anthropic-login", secret_file=None, entry_name="studio-assistant", base_url=None)
    reg.require_clean_anthropic_env(r)
    if r.model not in ASSISTANT_MODELS:
        raise ValueError("model not allowed")
    if problem := reg.resolved_problem("builder", r):
        raise RoleUnavailable("builder", [problem])
    return factory.build_for(reg, r)


def _claude_sdk(env, make):
    """The builder's Claude entry on the studio's own credential: (sdk, kind), or None when none is configured."""
    login = env.get(LOGIN_FLAG) == "1"
    path = env.get(KEY_ENV)
    if login:
        make, path, kind = (_sdk_login if make is _sdk else make), "login", "anthropic-login"
    else:
        kind = "anthropic-key"
    if not path:
        log.warning("no key configured (%s unset): model calls are refused", KEY_ENV)
        return None
    return make(path), kind


def build_model(env=os.environ, *, make=_sdk, registry=None):
    """The role `builder` as configured. A Claude entry runs on the studio's own key (or the opt-in login) and only on
    ASSISTANT_MODELS; any other entry (a local model) is built like every other role's, once the role's start-up check
    passes (it needs a forced tool, so an openai-compatible entry must have passed its probe)."""
    from synapse.providers import factory
    from synapse.providers.config import load_config
    from synapse.providers.registry import Providers, RoleUnavailable
    try:
        reg = registry or Providers(load_config())
        r = reg.resolve("builder")
        if r.kind.startswith("anthropic"):
            got = _claude_sdk(env, make)
        else:
            reg.startup_check(["builder"]).raise_for("builder")
            got = factory.make_sdk("builder", registry=reg), r.kind
    except RoleUnavailable as e:  # config text only (entry names, what the role lacks), as the observer logs it
        log.warning("builder entry refused (%s): model calls are refused", "; ".join(e.reasons))
        return NoKey()
    except Exception as e:  # noqa: BLE001  a bad file or config: refuse model calls, say which kind of failure, never the text
        log.warning("model not usable (%s): model calls are refused", type(e).__name__)
        return NoKey()
    if got is None:
        return NoKey()
    sdk, kind = got
    m = ClaudeForced(sdk)
    m.credential_kind = kind  # a word, never a path or a value
    return m
