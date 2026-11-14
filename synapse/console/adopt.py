"""The real adopter: a bind is accepted only when call-state, after re-reading flows/, reports it adopted.

Adopted means `verified` is true and some line entry equals the bound flow, version and sha256. (The seam passes no
line id, so another line already on that exact version would also match; the bind just wrote this line's pin first.)
Any failure to ask is an exception, so the route answers 503: never an allow.
"""
import asyncio

from .callstate_client import CallState, CallStateDown, NotConfigured
from .flows_api import AdoptResult, FlowsConfig, _registry


def make_adopter(client: CallState, hub, cfg: FlowsConfig):
    def run(coro):
        loop = hub.loop
        if loop is not None and loop.is_running():  # the client belongs to the server's loop
            return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=10)
        return asyncio.run(coro)

    def adopt(flow: str, version: str) -> AdoptResult:
        if not getattr(client, "configured", True):
            raise NotConfigured("missing")
        entry = _registry(cfg).flows.get(flow)
        v = entry.versions.get(version) if entry else None
        if v is None:
            return AdoptResult(False, "unknown_version")
        r = run(client.reload_flows())  # P1: re-read, verify, adopt now
        if not isinstance(r, dict) or not isinstance(r.get("lines"), dict):
            raise CallStateDown("shape")
        ok = r.get("verified") is True and any(
            isinstance(l, dict) and (l.get("flow"), l.get("version"), l.get("sha256")) == (flow, version, v.sha256)
            for l in r["lines"].values())
        return AdoptResult(ok, "" if ok else "not_adopted")
    return adopt
