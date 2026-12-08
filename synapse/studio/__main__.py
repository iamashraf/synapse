import logging
import os
import threading
from pathlib import Path

from synapse.serving import serve
from synapse.providers.secrets import check_secret_env
from synapse.studio import seed
from synapse.studio.service import build_service, tls_policy, with_token
from synapse.tls import switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls

PORT = int(os.environ.get("STUDIO_PORT", "8804"))


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is plain http."""
    if (folder := switch.server_folder(env, calls_services=False)) is None:
        return []
    return [Listener("studio", env.get("STUDIO_HOST", "127.0.0.1"), int(env.get("STUDIO_PORT", "8804")), folder, True)]


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    check_secret_env()
    app = build_service(port=PORT)
    if app.state.publisher is not None:
        threading.Thread(target=app.state.publisher.loop, args=(threading.Event(),), name="bundle-publisher", daemon=True).start()
    data = Path(os.environ.get("STUDIO_DB", "/data/studio.db")).parent
    threading.Thread(target=seed.serve, args=(app.state.studio, data, threading.Event()), name="seed", daemon=True).start()
    if listeners := build_listeners():
        serve_tls(app, listeners, tls_policy())
    else:
        serve(with_token(app), host=os.environ.get("STUDIO_HOST", "127.0.0.1"), port=PORT)  # plain http: only the bearer token authenticates


if __name__ == "__main__":
    main()
