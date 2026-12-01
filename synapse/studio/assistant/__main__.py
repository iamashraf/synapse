"""Entry point of the studio-assistant container: claim jobs from the studio service until told to stop, heartbeating on every
tick. SIGTERM or SIGINT ends it with exit 0. The studio's address is STUDIO_URL; the credential is a bearer token read from the
file STUDIO_SERVICE_TOKEN_FILE, or the client certificate when the URL is https."""
import logging
import os
import signal
import threading
import time

import httpx

from synapse.prompts import PROMPTS_ROOT
from synapse.prompts.render import render
from synapse.providers.secrets import read_secret_file
from synapse.studio.assistant.http import TIMEOUT, HttpPort, HttpQueue, Studio
from synapse.studio.assistant.limits import AssistantLimits
from synapse.studio.assistant.model import build_model
from synapse.studio.assistant.worker import AssistantWorker
from synapse.tls.clients import sync_transport

log = logging.getLogger("synapse.studio.assistant")
TICK_S, BACKOFF_S = 1.0, 5.0
PROMPT_VERSION = "v002.md"


def build_studio(env=os.environ) -> Studio:
    url = env.get("STUDIO_URL", "")
    if not url:
        raise ValueError("STUDIO_URL is required")
    headers = {}
    if path := env.get("STUDIO_SERVICE_TOKEN_FILE"):
        headers["Authorization"] = "Bearer " + read_secret_file(path, entry="studio-service-token").reveal()
    return Studio(httpx.Client(base_url=url, headers=headers, timeout=TIMEOUT, transport=sync_transport(url)))


def run(worker: AssistantWorker, stop: threading.Event, *, tick_s: float = TICK_S, backoff_s: float = BACKOFF_S) -> None:
    """One heartbeat and one claim per tick. A failed tick (the studio is down) waits longer and tries again."""
    while not stop.is_set():
        wait = tick_s
        try:
            if worker.run_once():
                continue  # more may be waiting
        except Exception as e:  # noqa: BLE001
            log.warning("tick failed: %s", type(e).__name__)  # the class only: an exception text can carry request data
            wait = backoff_s
        stop.wait(wait)


def main(env=os.environ, *, stop: threading.Event | None = None) -> int:
    logging.basicConfig(level=logging.INFO)
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
    studio = build_studio(env)
    port = HttpPort(studio)
    model = build_model(env, kept=port)
    worker = AssistantWorker(HttpQueue(studio), port, model, prompt=_prompt(), limits=AssistantLimits.from_env(env),
                             clock=time.monotonic)
    log.info("studio-assistant: started (credential: %s)", model.credential_kind)
    run(worker, stop)
    return 0


def _prompt() -> str:
    # shortcut: read PROMPT_VERSION directly; the registry has no studio_assistant row (its gate composes the spoken
    # rules of shared.md, which this text assistant does not get), so v001 stays on disk as history. Register once the gate can grade it.
    return render((PROMPTS_ROOT / "studio_assistant" / PROMPT_VERSION).read_text())


if __name__ == "__main__":
    raise SystemExit(main())
