import logging
import os
import re

import uvicorn


# Idle seconds a pooled client connection is kept. A turn gap exceeds httpx's 5 s default, which redid TLS every turn.
# The server closes later than the client, else the client would reuse a connection the server just dropped.
CLIENT_KEEPALIVE_S = 120.0
SERVER_KEEPALIVE_S = 125

_CUSTOMER = re.compile(r"(?<=/customers/)(?=[^/]*\d)[^/]+")  # any segment with a digit: a typed id, a malformed one too


class _NoQuery(logging.Filter):
    # the access log keeps method, path and status; the query string can carry caller speech (memory recall's ?q=)
    # and a customer id in the path keeps its two-digit tail only (/customers/C**34)
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, *rest = record.args
            record.args = (client, method, _CUSTOMER.sub(lambda m: f"C**{m[0][-2:]}" if len(m[0]) > 2 else "C**", str(target).partition("?")[0]), *rest)
        return True


def server_config(app, host: str, port: int, **options) -> uvicorn.Config:
    # proxy_headers=False: nothing trusted sits in front of these services, and uvicorn would otherwise rewrite the
    # client address from X-Forwarded-For whenever the TCP peer is loopback, which a caller can use to dodge per-client limits
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):  # the operators' telemetry (ADR 0130); once per process
        from synapse import otel  # lazy: synapse.tracing imports this module through synapse.tls
        otel.setup(os.environ.get("OTEL_SERVICE_NAME", ""))
        app = otel.instrument(app)
    config = uvicorn.Config(app, host=host, port=port, proxy_headers=False,
                           **{"timeout_keep_alive": SERVER_KEEPALIVE_S, **options})
    logging.getLogger("uvicorn.access").addFilter(_NoQuery())  # after Config, which sets the loggers up
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        otel.bridge_logger("uvicorn.error")  # an unhandled exception's line; it stops at the "uvicorn" logger, never root
    return config


def serve(app, host: str, port: int) -> None:
    uvicorn.Server(server_config(app, host, port)).run()
