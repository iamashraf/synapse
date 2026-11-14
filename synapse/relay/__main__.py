"""Run the trace relay: `python -m synapse.relay`. Reads LANGFUSE_UPSTREAM, LANGFUSE_KEY_FILE, RELAY_HOST, RELAY_PORT, TLS_SERVER_DIR."""
import logging
import os
from pathlib import Path

from synapse.relay.app import KeyFile, create_app
from synapse.tls import policies
from synapse.tls.asgi import Listener, serve


def main(env=os.environ) -> None:
    key = KeyFile(Path(env.get("LANGFUSE_KEY_FILE", "/run/secrets/langfuse_ingest")))  # a bad file stops startup before anything binds
    if not env.get("TLS_SERVER_DIR"):
        raise ValueError("TLS_SERVER_DIR is required: the relay only serves mutual TLS")
    app = create_app(env.get("LANGFUSE_UPSTREAM", "http://langfuse-web:3000"), key)
    serve(app, [Listener("relay", env.get("RELAY_HOST", "127.0.0.1"), int(env.get("RELAY_PORT", "8804")),
                         Path(env["TLS_SERVER_DIR"]), True)], policies.RELAY)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
