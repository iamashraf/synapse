"""The route tables: one RouteSpec per route, keyed like piece 15's tables ("<METHOD> <route path>", "MOUNT <path>").

Parts 7 to 11 fill these as each route is wired; Part 13 completes them.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class RouteSpec:
    action: str  # the policy action id the route is decided under
    listeners: frozenset[str]  # "public" and/or "internal"
    static: bool = False  # decided by the guard itself (no handler, no credential)


CALLSTATE_ROUTES: dict[str, RouteSpec] = {}
MEMORY_ROUTES: dict[str, RouteSpec] = {}
KNOWLEDGE_ROUTES: dict[str, RouteSpec] = {}
