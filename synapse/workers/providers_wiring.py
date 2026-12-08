"""Glue between the worker and the provider registry: the start-up check, the role log, the call-start ping, and the
two guards (a transfer to an agent whose model is refused, a summary the policy forbids). Names only in every log line."""
import asyncio
import functools
import json
import logging

from synapse.providers.config import load_config
from synapse.providers.factory import make_async_sdk, make_livekit_llm
from synapse.providers.logfilter import install as install_log_filter
from synapse.providers import roles
from synapse.providers.registry import Providers, StartReport

log = logging.getLogger(__name__)

ROLES_IN_USE = ("voice", "summariser")
PING_TIMEOUT = 2.0


def check_roles(registry: Providers) -> StartReport:
    own = {r.removeprefix("voice.") for r in registry.cfg.roles if r.startswith("voice.")}  # console-built agents too
    return registry.startup_check(ROLES_IN_USE, agents=sorted(roles.names() | own))


def check_providers(registry: Providers | None = None) -> StartReport:
    """Run at worker start (the main process and each job process). Logs one line per role, names only. The
    voice role not ok raises RoleUnavailable (the worker does not register); any other role is recorded and its
    callers get a fixed line when they need it. A broken providers file raises ConfigError naming the rule."""
    install_log_filter()  # livekit's retry warning must not log a provider's error body (caller speech)
    reg = registry or Providers(load_config())
    report = check_roles(reg)
    own = [r for r in reg.cfg.roles if r.startswith("voice.")]
    for role in (*ROLES_IN_USE, *own):
        r = reg.resolve(role)
        log.info(json.dumps({"event": "provider_role", "role": role, "entry": r.entry_name, "kind": r.kind,
                             "model": r.model, "data_leaves_machine": r.data_leaves_machine}))
        for why in report.reasons(role):
            log.warning("provider role %s not ok: %s", role, why)
        if role.split(".")[0] == "voice":
            from synapse.workers import compaction
            if not compaction.fits(window := r.capabilities.context_window):
                raise ValueError(f"CONTEXT_HISTORY_BUDGET {compaction.CONTEXT_HISTORY_BUDGET} does not fit role {role}'s context_window "
                                 f"{window}: twice the budget plus the prompt must fit; lower the budget")
    report.raise_for("voice")
    return report


def agent_models(deps, reg: Providers | None = None):
    """role -> (this call's model for it, whether it takes temperature); None: the session's `voice` model serves."""
    reg = reg or Providers(load_config())

    @functools.cache
    def make(role: str):
        if role == "voice" or role not in reg.cfg.roles:
            return None
        model = make_livekit_llm(role, registry=reg, pinned=pinned_by(deps))
        engine = getattr(deps, "engine", None)
        if engine is not None:
            model = engine.llm(model)
        if (evidence := getattr(deps, "evidence", None)) is not None:
            evidence.listen(model)  # usage, cost and compaction count it as the call's `voice` model
        return model, reg.accepts_sampling(role)
    return make


# One job per process, as pinned._built: what builds an agent's own model and voice. Unset (sim, tests): the session's.
_serves: dict = {}


def serve_agents(llm=None, tts=None) -> None:
    _serves.update(llm=llm, tts=tts)


def agent_llm(role: str):
    return make(role) if (make := _serves.get("llm")) else None


def agent_tts(speed: float):
    return make(speed) if (make := _serves.get("tts")) else None


def provider_ok(report: StartReport | None, agent: str) -> bool:
    return report is None or f"voice.{agent}" not in report.failed()


def require_ok(session, role: str) -> None:
    """Raise RoleUnavailable when the start-up check refused `role` (a session with no report is not checked)."""
    report = getattr(getattr(session, "userdata", None), "provider_report", None)
    if report is not None and role in report.failed():
        report.raise_for(role)


def pinned_by(deps):
    """True while a freeze confirmation is in flight: no model switch then."""
    lock = getattr(deps, "freeze_lock", None)
    return lambda: bool(lock and lock.locked())


def should_ping(reg: Providers, role: str, agent: str | None = None) -> bool:
    e = reg.cfg.providers[reg.resolve(role, agent).entry_name]
    return e.check_on_start if e.check_on_start is not None else e.kind != "anthropic-login"


async def reachable(reg: Providers | None = None, role: str = "voice", agent: str | None = None) -> bool:
    """The call-start check: GET /models through the entry's own client, PING_TIMEOUT seconds. A failure with a fallback
    configured is not a refusal: the fallback answers."""
    reg = reg or Providers(load_config())
    if not should_ping(reg, role, agent):
        return True
    r, sdk = reg.resolve(role, agent), None
    try:
        sdk = make_async_sdk(role, agent=agent, registry=reg)
        await asyncio.wait_for(sdk.list_models(), PING_TIMEOUT)
        return True
    except Exception as e:  # the type only: an error text can carry the provider's reply
        log.warning("call-start check of entry %s failed: %s", r.entry_name, type(e).__name__)
        return bool(r.fallback)
    finally:
        if sdk is not None:
            try:
                await sdk.close()
            except Exception as e:
                log.warning("call-start check client not closed: %s", type(e).__name__)
