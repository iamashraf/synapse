from synapse.logsetup import configure_logging
import os

import httpx

from synapse.mcpserver.app import Runner, create_app
from synapse.providers.secrets import check_secret_env
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls
from synapse.tls.clients import async_transport


def _port(env) -> int:
    return int(env.get("MCP_PORT", "8822"))


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. The server calls call-state, so it needs TLS_CLIENT_DIR too."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("mcp", env.get("MCP_HOST", "127.0.0.1"), _port(env), folder, True)]


def build_app(env=os.environ):
    url = env.get("CALLSTATE_URL", "http://127.0.0.1:8800")
    callstate = httpx.AsyncClient(base_url=url, transport=async_transport(url), timeout=2.0)
    # the apps sit on an internal network only this server joins, and check nothing themselves: plain http
    # shortcut: no TLS to the demo apps; give them a server identity when a real system of record goes behind this server
    apps = {"crm": env.get("MCP_CRM_URL", "http://127.0.0.1:8820"), "delivery": env.get("MCP_DELIVERY_URL", "http://127.0.0.1:8821")}
    dbs, upstreams = sources(env)
    return create_app(Runner(callstate, apps, httpx.AsyncClient(), dbs=dbs, upstreams=upstreams))


def sources(env=os.environ) -> tuple[dict[str, str], dict[str, str]]:
    """What sql and third-party mcp tools may name; unset, those tools fail. MCP_UPSTREAMS: "name=https://host/mcp/,..."."""
    dbs = {k: v for k in ("crm", "delivery") if (v := env.get(f"MCP_SQL_{k.upper()}"))}
    upstreams = {}
    for x in filter(None, (x.strip() for x in env.get("MCP_UPSTREAMS", "").split(","))):
        name, _, url = x.partition("=")
        if not (name.strip() and url.strip()):
            raise ValueError(f"MCP_UPSTREAMS entry {x!r} is not name=url")
        upstreams[name.strip()] = url.strip()
    return dbs, upstreams


def main() -> None:
    configure_logging()
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    listeners = build_listeners()
    app = build_app()
    if listeners:
        serve_tls(app, listeners, policies.MCP)
    else:
        serve(app, host=os.environ.get("MCP_HOST", "127.0.0.1"), port=_port(os.environ))


if __name__ == "__main__":
    main()
