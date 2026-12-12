import logging
import os
import threading
import time
from pathlib import Path

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing
from synapse.memory.app import create_app
from synapse.providers.secrets import check_secret_env
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls

log = logging.getLogger("synapse.memory")


def _address(env=os.environ) -> tuple[str, int]:
    return env.get("MEMORY_HOST", "127.0.0.1"), int(env.get("MEMORY_PORT", "8801"))


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. Memory calls call-state, so it also needs TLS_CLIENT_DIR."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("memory", *_address(env), folder, True)]


SWEEP_EVERY = 24 * 3600


def _sweep_daily(app) -> None:
    while True:
        time.sleep(SWEEP_EVERY)
        try:
            app.state.sweep()
        except Exception as e:
            log.warning("retention sweep failed: %s", type(e).__name__)


def audit_chain(env=os.environ) -> Chain | None:
    """The signed audit chain when AUDIT_DIR and AUDIT_KEY_DIR are set (compose); none on a plain local run, which keeps audit.jsonl."""
    if not (env.get("AUDIT_DIR") and env.get("AUDIT_KEY_DIR")):
        log.warning("AUDIT_DIR or AUDIT_KEY_DIR unset: memory audit rows go to the unsigned audit.jsonl")
        return None
    chain = Chain("memory", Path(env["AUDIT_DIR"]), KeyRing(Path(env["AUDIT_KEY_DIR"])))
    chain.open()   # a locked or unreadable audit folder stops the start: the service never runs without the log it was told to keep
    return chain


def main() -> None:
    check_secret_env()
    listeners = build_listeners()
    app = create_app(chain=audit_chain())
    threading.Thread(target=_sweep_daily, args=(app,), daemon=True, name="memory-retention").start()
    if listeners:
        serve_tls(app, listeners, policies.MEMORY)
    else:
        # loopback by default; a container sets MEMORY_HOST, publish it on 127.0.0.1 only
        serve(app, *_address())


if __name__ == "__main__":
    main()
