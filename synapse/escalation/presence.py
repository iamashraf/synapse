"""Agent presence rules: which self-moves are allowed, and heartbeat expiry."""
from dataclasses import replace

from .model import Presence

# 75 s: browsers throttle a hidden desk tab's timers to about one per minute, so 75 s survives one throttled beat.
# A stale seat costs at most one failed offer: the offer path already falls back after its timeout.
HEARTBEAT_TTL = 75.0
_SELF_STATES = ("ready", "not_ready", "offline")
_SELF_REASONS = ("break", "meal", "training", "meeting")


def valid_move(current: str, current_reason: str | None, to: str, reason: str | None) -> str | None:
    if current in ("reserved", "on_call"):
        return f"cannot leave {current} by hand"
    if to not in _SELF_STATES:
        return f"cannot move to {to}"
    if to == "not_ready" and reason not in _SELF_REASONS:
        return f"not_ready needs a reason from {', '.join(_SELF_REASONS)}"
    if to != "not_ready" and reason is not None:
        return f"{to} takes no reason"
    return None


def signed_in(p: Presence, now: float) -> bool:
    return p.state != "offline" and now - p.last_heartbeat < HEARTBEAT_TTL


def reachable(p: Presence, now: float) -> bool:
    """Signed in and no desk page left since the last beat: who the router may offer to and a transfer counts as staff."""
    return signed_in(p, now) and p.left_at is None


def expire_heartbeat(p: Presence, now: float) -> Presence | None:
    if now - p.last_heartbeat < HEARTBEAT_TTL:
        return None
    if p.state in ("ready", "wrap_up") or (p.state == "not_ready" and p.reason != "connection_lost"):
        return replace(p, state="not_ready", reason="connection_lost", since=now)
    return None
