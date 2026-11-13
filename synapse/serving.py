import logging

import uvicorn


class _NoQuery(logging.Filter):
    # the access log keeps method, path and status; the query string can carry caller speech (memory recall's ?q=)
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, *rest = record.args
            record.args = (client, method, str(target).partition("?")[0], *rest)
        return True


def server_config(app, host: str, port: int, **options) -> uvicorn.Config:
    # proxy_headers=False: nothing trusted sits in front of these services, and uvicorn would otherwise rewrite the
    # client address from X-Forwarded-For whenever the TCP peer is loopback, which a caller can use to dodge per-client limits
    config = uvicorn.Config(app, host=host, port=port, proxy_headers=False, **options)
    logging.getLogger("uvicorn.access").addFilter(_NoQuery())  # after Config, which sets the loggers up
    return config


def serve(app, host: str, port: int) -> None:
    uvicorn.Server(server_config(app, host, port)).run()
