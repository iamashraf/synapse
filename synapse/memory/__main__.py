import os

from synapse.memory.app import create_app
from synapse.providers.secrets import check_secret_env
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. Memory calls call-state, so it also needs TLS_CLIENT_DIR."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("memory", env.get("MEMORY_HOST", "127.0.0.1"), int(env.get("MEMORY_PORT", "8801")), folder, True)]


def main() -> None:
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    listeners = build_listeners()
    app = create_app()
    if listeners:
        serve_tls(app, listeners, policies.MEMORY)
    else:
        # loopback by default; a container sets MEMORY_HOST, publish it on 127.0.0.1 only
        serve(app, host=os.environ.get("MEMORY_HOST", "127.0.0.1"), port=int(os.environ.get("MEMORY_PORT", "8801")))


if __name__ == "__main__":
    main()
