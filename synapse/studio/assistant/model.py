"""The assistant's model: its own key from a file, and a spend cap. STUDIO_ANTHROPIC_KEY_FILE names a mode-600 file; unset,
unreadable or empty means no key, and every model call is refused (the service still starts). The key is read once, held only
in the SDK, and no log line ever carries it or the file's content. STUDIO_SPEND_CAP_USD (default 20) stops model calls once the
usage ledger's cost reaches it."""
import logging
import math
import os
from dataclasses import replace

from synapse.evals.client import MODEL, BudgetExceeded
from synapse.providers.capabilities import ASSISTANT_MODELS
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.studio.assistant.worker import ClaudeForced, ModelReply
from synapse.usage import UsageLedger

log = logging.getLogger("synapse.studio.assistant")
KEY_ENV, CAP_ENV, DEFAULT_CAP_USD = "STUDIO_ANTHROPIC_KEY_FILE", "STUDIO_SPEND_CAP_USD", 20.0


def spend_cap(env=os.environ) -> float:
    raw = env.get(CAP_ENV, "")
    if not raw:
        return DEFAULT_CAP_USD
    try:
        v = float(raw)
    except ValueError:
        v = math.nan
    if not (math.isfinite(v) and v > 0):
        raise ValueError(f"{CAP_ENV} must be a positive number")  # never the value: a mistyped secret must not be echoed
    return v


class SpendCapped:
    """An SDK that records each reply's usage in the ledger and refuses the next call once the cost has reached the cap.
    shortcut: the check is before the call, so one call can pass the cap by its own cost; the ledger is per process, so a
    restart starts at zero. Upgrade by persisting spend in the studio store."""

    def __init__(self, inner, ledger: UsageLedger, cap_usd: float):
        self._inner, self.ledger, self.cap_usd = inner, ledger, cap_usd
        self.messages = self
        self.resolved = getattr(inner, "resolved", None)

    def create(self, **kw):
        try:
            spent = self.ledger.cost_usd()
        except KeyError:
            raise ModelRejected("unpriced model") from None  # a model with no price row is not free
        if spent >= self.cap_usd:
            raise BudgetExceeded("spend cap reached")
        r = self._inner.create(**kw)
        self.ledger.record_sdk("assistant", r.usage, model=kw.get("model") or MODEL)
        return r


class NoKey:
    """The model when no key is configured: it answers every call with an outage."""
    model = "claude-haiku-5-5"

    def call(self, system, messages, tools, *, budget_tokens) -> ModelReply:
        raise ModelUnavailable("no key configured")


def _sdk(path: str):
    from synapse.providers import factory
    from synapse.providers.config import load_config
    from synapse.providers.registry import Providers
    reg = Providers(load_config())
    r = replace(reg.resolve("builder", None), kind="anthropic-key", secret_file=path, entry_name="studio-assistant", base_url=None)
    reg.require_clean_anthropic_env(r)
    if r.model not in ASSISTANT_MODELS:
        raise ValueError("model not allowed")
    return factory._build(r, is_async=False)


def build_model(env=os.environ, *, make=_sdk, ledger: UsageLedger | None = None):
    cap = spend_cap(env)  # a bad cap stops start-up
    path = env.get(KEY_ENV)
    if not path:
        log.warning("no key configured (%s unset): model calls are refused", KEY_ENV)
        return NoKey()
    try:
        sdk = make(path)
    except Exception as e:  # noqa: BLE001  a bad file or config: refuse model calls, say which kind of failure, never the text
        log.warning("key not usable (%s): model calls are refused", type(e).__name__)
        return NoKey()
    return ClaudeForced(SpendCapped(sdk, ledger if ledger is not None else UsageLedger(), cap))
