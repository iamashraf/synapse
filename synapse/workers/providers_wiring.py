"""Glue between the worker and the provider registry: the start-up check, the role log, the call-start ping, and the
two guards (a transfer to an agent whose model is refused, a summary the policy forbids). Names only in every log line."""
import asyncio
import json
import logging

from synapse import specialists
from synapse.providers.config import load_config
from synapse.providers.factory import make_async_sdk
from synapse.providers.logfilter import install as install_log_filter
from synapse.providers.registry import Providers, StartReport
from synapse.workers import lines

log = logging.getLogger(__name__)

ROLES_IN_USE = ("voice", "summariser")  # what the worker calls today; the other roles belong to other services
PING_TIMEOUT = 2.0


def check_roles(registry: Providers) -> StartReport:
    return registry.startup_check(ROLES_IN_USE, agents=sorted(specialists.names() | {specialists.FRONT_DOOR}))


def check_providers(registry: Providers | None = None) -> StartReport:
    """Run at worker start (the main process and each job process). Logs one line per role, names only. The front
    door's voice role not ok raises RoleUnavailable (the worker does not register); any other role is recorded and its
    callers get a fixed line when they need it. A broken providers file raises ConfigError naming the rule."""
    install_log_filter()  # livekit's own retry warning must not log a provider's error body (caller speech)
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
            from synapse.workers import compaction  # lazy: compaction imports base, which imports this
            if not compaction.fits(window := r.capabilities.context_window):
                raise ValueError(f"CONTEXT_HISTORY_BUDGET {compaction.CONTEXT_HISTORY_BUDGET} does not fit role {role}'s context_window "
                                 f"{window}: twice the budget plus the prompt must fit; lower the budget")
    for role in own:
        log.warning("role %s has its own entry, but one model serves every agent of a call until the per-agent model "
                    "lands; the call uses the entry of voice.%s", role, specialists.FRONT_DOOR)
    report.raise_for(f"voice.{specialists.FRONT_DOOR}")
    return report


def provider_ok(report: StartReport | None, agent: str) -> bool:
    return report is None or f"voice.{agent}" not in report.failed()


def require_ok(session, role: str) -> None:
    """Raise RoleUnavailable when the start-up check refused `role` (a session with no report is not checked)."""
    report = getattr(getattr(session, "userdata", None), "provider_report", None)
    if report is not None and role in report.failed():
        report.raise_for(role)


def pinned_by(deps):
    """True while a freeze confirmation is in flight: no model switch then (the read-back and its answer stay on one)."""
    lock = getattr(deps, "freeze_lock", None)
    return lambda: bool(lock and lock.locked())


def should_ping(reg: Providers, role: str, agent: str | None = None) -> bool:
    e = reg.cfg.providers[reg.resolve(role, agent).entry_name]
    return e.check_on_start if e.check_on_start is not None else e.kind != "anthropic-login"


async def reachable(reg: Providers | None = None, role: str = "voice", agent: str | None = specialists.FRONT_DOOR) -> bool:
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
            except Exception:
                pass


async def say_unavailable_and_end(session, ctx) -> None:
    try:
        await session.say(lines.MODEL_UNAVAILABLE, allow_interruptions=False)
    finally:
        ctx.shutdown("model unavailable")
