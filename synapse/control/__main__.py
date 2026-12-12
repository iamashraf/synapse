"""python -m synapse.control: the observer service. CALLSTATE_URL, STAFF_TOKEN_FILE (read-only feed), OBSERVER_SPEND_FILE and
OBSERVER_SPEND_CAP_USD (the day's cap, cloud only), OBSERVER_INTERVENTIONS (kinds it may propose; call-state's own list decides).

It never stops on a missing prompt, login or model: each observer that cannot run reports so per line (coverage), and the
call's Explain shows it as not running. It never crash-loops: a setup it cannot use is logged every few minutes instead."""
import asyncio
import logging
import os
import signal

from opentelemetry import trace

from synapse import otel, usage
from synapse.control.client import CallStateControl
from synapse.control.engine import Engine, env_number
from synapse.control.observers import observer_prompts
from synapse.control.service import CappedModel, Coverage, ObserverService, feed_client, poll
from synapse.control.spend import DaySpend
from synapse.interventions import allowed_kinds
from synapse.providers.secrets import read_secret_file
from synapse.tls.clients import async_transport
from synapse.tracing import make_provider

log = logging.getLogger("synapse.observer")
REPEAT_S = 300.0
CAP_USD = env_number("OBSERVER_SPEND_CAP_USD", 2.0)
WARM_TIMEOUT_S = 120.0  # a cold 8B load on the host; the warm call runs beside the feed, never in a call's path
MODELS = {"guard": "guardrail", "sentiment": "sentiment", "quality": "quality", "reviewer": "reviewer"}


async def idle(why: str) -> None:
    """Nothing can be read or posted: say so every few minutes instead of crash-looping."""
    while True:
        log.error("observer DEGRADED, no model calls and no coverage: %s", why)
        await asyncio.sleep(REPEAT_S)


async def warm(models: dict) -> None:
    """Local profile, at start: one 1-token call per observer entry, so a call's first guard verdict (GUARD_TIMEOUT_S) does not
    wait on Ollama loading the model. Never raises: a model that is not warm only means a slower first line."""
    seen = set()
    for m in models.values():
        sdk = getattr(m, "_sdk", None)
        entry = getattr(getattr(sdk, "resolved", None), "entry_name", None)
        if sdk is None or entry in seen:
            continue
        seen.add(entry)
        try:
            await asyncio.wait_for(sdk.messages.create(max_tokens=1, messages=[{"role": "user", "content": "hi"}]), WARM_TIMEOUT_S)
            log.info("observer model warm: entry=%s", entry)
        except Exception as e:
            log.warning("observer model not warmed: entry=%s %s", entry, type(e).__name__)


def build_model(role: str, agent: str | None, prompts: dict, spend: DaySpend, registry=None) -> CappedModel | None:
    """The role's bound model (observer.<agent> first), or None when it cannot be set up (no login, unknown or refused entry,
    or an entry without what the role needs: an observer forces its tool, so an entry that cannot is refused here)."""
    from synapse.providers.config import load_config
    from synapse.providers.factory import make_async_sdk
    from synapse.providers.registry import Providers
    try:
        reg = registry or Providers(load_config())
        r = reg.resolve(role, agent)
        for name in (r.entry_name, *([r.escalate] if r.escalate else [])):
            if why := reg._entry_problem(role, name, egress=None):  # the start-up check the worker and regate run (config text only)
                log.error("observer model not set up: role=%s observer=%s %s; it reports no_model per line", role, agent, why)
                return None
        sdk = make_async_sdk(role, agent=agent, registry=reg)
        esc = getattr(sdk.resolved, "escalate", None)
        return CappedModel(sdk, prompts, escalate_sdk=make_async_sdk(role, agent=agent, entry=esc, registry=reg) if esc else None, spend=spend)
    except Exception as e:
        log.error("observer model not set up: role=%s observer=%s %s; it reports no_model per line", role, agent, type(e).__name__)
        return None


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    usage.declare_process(usage.ExecMode.LIVE, "control")
    otel.setup("observer")
    try:
        provider = make_provider("observer")
    except Exception as e:  # tracing is optional: the service runs without it
        log.error("tracing not set up: %s", type(e).__name__)
        provider = None
    try:
        url = os.environ["CALLSTATE_URL"]
        staff = read_secret_file(os.environ["STAFF_TOKEN_FILE"], entry="STAFF_TOKEN_FILE").reveal()
    except Exception as e:
        await idle(f"no feed: {type(e).__name__}")
        return
    try:
        kinds = allowed_kinds(os.environ.get("OBSERVER_INTERVENTIONS", ""))
    except ValueError as e:
        log.error("%s: proposing none (score-only)", e)
        kinds = frozenset()
    prompts, missing = observer_prompts()
    for name, why in missing.items():
        log.error("observer %s has no active prompt (%s): it reports no_prompt per line. docs/observer-prompts.md", name, why)
    local = os.environ.get("SYNAPSE_MODEL_PROFILE") == "local"
    spend = DaySpend(os.environ.get("OBSERVER_SPEND_FILE"), CAP_USD, applies=not local)
    try:  # one config read for every role; if it fails, each build_model retries and logs its own no_model
        from synapse.providers.config import load_config
        from synapse.providers.registry import Providers
        reg = Providers(load_config())
    except Exception:  # noqa: BLE001 each build_model retries the read and logs its own no_model
        reg = None
    models = {n: build_model("observer", p, prompts, spend, reg) for n, p in MODELS.items()}
    models["supervisor"] = build_model("supervisor", None, prompts, spend, reg)
    cs = CallStateControl(url, "", async_transport(url))
    tracer = provider.get_tracer("synapse.observer") if provider else trace.get_tracer("synapse.observer")
    engine = Engine(None, cs, tracer, prompts, guard=True, models=models, kinds=kinds)
    log.info("observer up: profile=%s cap=%s interventions=%s", "local" if local else "cloud",
             "off (local)" if local else f"{CAP_USD} USD/day", ",".join(sorted(kinds)) or "none (score-only)")
    svc, stop = ObserverService(engine, coverage=Coverage(cs)), asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)  # the loops finish their queue, then return
    async with feed_client(url, staff) as http:
        await asyncio.gather(poll(svc, http, stop), svc.run(stop), *([warm(models)] if local else []))
    await svc.coverage.flush()
    await cs.aclose()


if __name__ == "__main__":
    asyncio.run(main())
