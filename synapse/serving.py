import uvicorn


def server_config(app, host: str, port: int) -> uvicorn.Config:
    # proxy_headers=False: nothing trusted sits in front of these services, and uvicorn would otherwise rewrite the
    # client address from X-Forwarded-For whenever the TCP peer is loopback, which a caller can use to dodge per-client limits
    return uvicorn.Config(app, host=host, port=port, proxy_headers=False)


def serve(app, host: str, port: int) -> None:
    uvicorn.Server(server_config(app, host, port)).run()
