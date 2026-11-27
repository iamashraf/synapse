import logging
import os
import threading
import time

from synapse.memory.app import create_app
from synapse.providers.secrets import check_secret_env
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls

log = logging.getLogger("synapse.memory")


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. Memory calls call-state, so it also needs TLS_CLIENT_DIR."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("memory", env.get("MEMORY_HOST", "127.0.0.1"), int(env.get("MEMORY_PORT", "8801")), folder, True)]


SWEEP_EVERY = 24 * 3600  # the fact retention sweep (ADR 0102); create_app runs it once at startup


def _sweep_daily(app) -> None:
    while True:
        time.sleep(SWEEP_EVERY)
        try:
            app.state.sweep()
        except Exception as e:  # the type only; the next day retries
            log.warning("retention sweep failed: %s", type(e).__name__)


def main() -> None:
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    listeners = build_listeners()
    app = create_app()
    threading.Thread(target=_sweep_daily, args=(app,), daemon=True, name="memory-retention").start()
    if listeners:
        serve_tls(app, listeners, policies.MEMORY)
    else:
        # loopback by default; a container sets MEMORY_HOST, publish it on 127.0.0.1 only
        serve(app, host=os.environ.get("MEMORY_HOST", "127.0.0.1"), port=int(os.environ.get("MEMORY_PORT", "8801")))


if __name__ == "__main__":
    main()
