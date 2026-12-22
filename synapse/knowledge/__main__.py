import os

from synapse.knowledge import result as gate
from synapse.logsetup import configure_logging
from synapse.providers.secrets import check_secret_env
from synapse.knowledge.app import KEEP_WARM_S, create_app
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls


def _address(env=os.environ) -> tuple[str, int]:
    return env.get("KNOWLEDGE_HOST", "127.0.0.1"), int(env.get("KNOWLEDGE_PORT", "8802"))


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. Knowledge calls call-state, so it also needs TLS_CLIENT_DIR."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("knowledge", *_address(env), folder, True)]


def main() -> None:
    configure_logging()
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    if value := os.environ.get("KNOWLEDGE_GATE_THRESHOLD"):
        gate.configure_threshold(float(value))   # below the hard floor stops startup
    listeners = build_listeners()
    app = create_app(keep_warm=KEEP_WARM_S)
    if listeners:
        serve_tls(app, listeners, policies.KNOWLEDGE)
    else:
        # loopback by default; a container sets KNOWLEDGE_HOST and publishes no port
        serve(app, *_address())


if __name__ == "__main__":
    main()
