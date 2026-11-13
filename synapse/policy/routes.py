"""The route tables: one RouteSpec per route, keyed like piece 15's tables ("<METHOD> <route path>", "MOUNT <path>").

Parts 7 to 11 fill these as each route is wired; Part 13 completes them.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class RouteSpec:
    action: str  # the policy action id the route is decided under
    listeners: frozenset[str]  # "public" and/or "internal"
    static: bool = False  # decided by the guard itself (no handler, no credential)


_P, _I = frozenset({"public"}), frozenset({"internal"})

CALLSTATE_ROUTES: dict[str, RouteSpec] = {
    "POST /calls": RouteSpec("call.create", _P),
    "POST /calls/{call_id}/verify": RouteSpec("call.verify", _P),
    "POST /calls/{call_id}/end": RouteSpec("call.end", _P | _I),
    "GET /calls/{call_id}/state": RouteSpec("call.read_state", _I),
    "GET /calls/{call_id}/record": RouteSpec("call.read_record", _I),
    "POST /calls/{call_id}/caller_joined": RouteSpec("call.caller_joined", _I),
    "POST /calls/{call_id}/closed": RouteSpec("call.closed", _I),
    "POST /calls/{call_id}/handoff": RouteSpec("call.handoff", _I),
    "POST /calls/{call_id}/joined": RouteSpec("call.joined", _I),
    **{f"POST /calls/{{call_id}}/action/{n}": RouteSpec(f"bank.{n}", _I)
       for n in ("list_cards", "request_freeze", "confirm_freeze", "freeze_card")},
    "MOUNT /": RouteSpec("page.read", _P, static=True),
    "MOUNT /sdk": RouteSpec("page.read", _P, static=True),
    "GET /healthz": RouteSpec("health.read", _I, static=True),
}
MEMORY_ROUTES: dict[str, RouteSpec] = {}
KNOWLEDGE_ROUTES: dict[str, RouteSpec] = {}
