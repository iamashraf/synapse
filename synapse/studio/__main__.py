import logging
import os

from synapse.serving import serve
from synapse.studio.service import build_service, tls_policy, with_token
from synapse.tls import switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls

PORT = int(os.environ.get("STUDIO_PORT", "8804"))


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    app = build_service(port=PORT)
    host = os.environ.get("STUDIO_HOST", "127.0.0.1")
    if (folder := switch.server_folder(os.environ, calls_services=False)) is not None:
        serve_tls(app, [Listener("studio", host, PORT, folder, True)], tls_policy())
    else:
        serve(with_token(app), host=host, port=PORT)  # plain http: only the bearer token authenticates


if __name__ == "__main__":
    main()
