import logging
import os

from synapse.knowledge.app import create_app
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. Knowledge calls call-state, so it also needs TLS_CLIENT_DIR."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("knowledge", env.get("KNOWLEDGE_HOST", "127.0.0.1"), int(env.get("KNOWLEDGE_PORT", "8802")), folder, True)]


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    listeners = build_listeners()
    app = create_app()
    if listeners:
        serve_tls(app, listeners, policies.KNOWLEDGE)
    else:
        # loopback by default; a container sets KNOWLEDGE_HOST and publishes no port
        serve(app, host=os.environ.get("KNOWLEDGE_HOST", "127.0.0.1"), port=int(os.environ.get("KNOWLEDGE_PORT", "8802")))


if __name__ == "__main__":
    main()
