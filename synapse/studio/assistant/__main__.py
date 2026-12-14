"""Entry point of the studio-assistant container: claim jobs from the studio service until told to stop, heartbeating on every
tick. SIGTERM or SIGINT ends it with exit 0. The studio's address is STUDIO_URL; the credential is a bearer token read from the
file STUDIO_SERVICE_TOKEN_FILE, or the client certificate when the URL is https."""
import logging
import os
import signal
import threading
import time

import httpx

from synapse import otel, tracing, usage
from synapse.logsetup import configure_logging
from synapse.prompts import PROMPTS_ROOT
from synapse.prompts.render import render
from synapse.studio import agent_eval, improve
from synapse.providers.secrets import read_secret_file
from synapse.studio.assistant.http import TIMEOUT, HttpPort, HttpQueue, Studio
from synapse.studio.assistant.limits import AssistantLimits, eval_workers
from synapse.studio.assistant.model import build_model
from synapse.studio.assistant.worker import AssistantWorker
from synapse.tls.clients import sync_transport

log = logging.getLogger("synapse.studio.assistant")
TICK_S, BACKOFF_S = 1.0, 5.0
PROMPT_VERSION = "v006.md"


def build_studio(env=os.environ) -> Studio:
    url = env.get("STUDIO_URL", "")
    if not url:
        raise ValueError("STUDIO_URL is required")
    headers = {}
    if path := env.get("STUDIO_SERVICE_TOKEN_FILE"):
        headers["Authorization"] = "Bearer " + read_secret_file(path, entry="studio-service-token").reveal()
    return Studio(httpx.Client(base_url=url, headers=headers, timeout=TIMEOUT, transport=sync_transport(url)))


def setup_tracing(env=os.environ):
    """Builder chat turns in Langfuse, through the operators' collector, which holds the Langfuse key: this process holds none.
    Off (None) unless OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set (`stack.sh otel`)."""
    provider = tracing.collector_provider("studio-assistant", "assistant.turn", env)
    if provider is None:
        return None
    try:
        from synapse.providers.config import load_config
        from synapse.providers.registry import Providers, free_models
        tracing.use_free_models(free_models(Providers(load_config())))
    except Exception as e:  # tracing never stops the worker: a local model's cost then shows blank in Langfuse
        log.warning("free model prices not read: %s", type(e).__name__)
    tracing.use_moments(provider)
    usage.add_sink(tracing.generation_sink)
    return provider


def run(worker: AssistantWorker, stop: threading.Event, *, evals=lambda: False, tick_s: float = TICK_S, backoff_s: float = BACKOFF_S) -> None:
    """One heartbeat and one claim per tick. A failed tick (the studio is down) waits longer and tries again."""
    while not stop.is_set():
        wait = tick_s
        try:
            if worker.run_once() or evals():  # a chat turn goes first
                continue
        except Exception as e:  # noqa: BLE001
            log.warning("tick failed: %s", type(e).__name__)  # the class only: an exception text can carry request data
            wait = backoff_s
        stop.wait(wait)


def run_evals(work, stop: threading.Event, workers: int, *, tick_s: float = TICK_S, backoff_s: float = BACKOFF_S) -> list[threading.Thread]:
    """`workers` threads, each claiming and running one eval at a time with `work()` (False when none waits). The studio's
    per-gate lease keeps two of them off one gate. A failed tick waits longer and tries again."""
    def loop() -> None:
        while not stop.is_set():
            wait = tick_s
            try:
                if work():
                    continue
            except Exception as e:  # noqa: BLE001
                log.warning("eval tick failed: %s", type(e).__name__)
                wait = backoff_s
            stop.wait(wait)

    threads = [threading.Thread(target=loop, name=f"eval-{i}", daemon=True) for i in range(workers)]
    for t in threads:
        t.start()
    return threads


def main(env=os.environ, *, stop: threading.Event | None = None) -> int:
    configure_logging()
    otel.setup("studio-assistant", env)
    provider = setup_tracing(env)
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
    studio = build_studio(env)
    port = HttpPort(studio)
    limits = AssistantLimits.from_env(env)
    model = build_model(env)
    if hasattr(model, "timeout_s"):
        model.timeout_s = max(1.0, limits.model_timeout_s - 1)  # ends just before the worker's own wait gives up
    worker = AssistantWorker(HttpQueue(studio), port, model, prompt=_prompt(), limits=limits, clock=time.monotonic,
                             tracer=provider.get_tracer("synapse.studio.assistant") if provider else None)
    log.info("studio-assistant: started (credential: %s)", model.credential_kind)
    n = eval_workers(env)
    log.info("studio-assistant: %d eval worker(s)", n)
    run_evals(lambda: agent_eval.work_once(studio), stop, n)  # httpx.Client is thread-safe
    run(worker, stop, evals=lambda: improve.work_once(studio))
    if provider:
        tracing.flush(provider)
    return 0


def _prompt() -> str:
    return render((PROMPTS_ROOT / "studio_assistant" / PROMPT_VERSION).read_text())


if __name__ == "__main__":
    raise SystemExit(main())
