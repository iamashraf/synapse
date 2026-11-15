"""Audit trail seam: one writer interface. The HMAC-chained audit library replaces JsonlAudit later.

Rows have no free-text field: `reason` is a code from a closed set. `actor` is a user id, or None when the user
is unknown (a failed sign-in never records the typed name, a hash of it or a source address).
"""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

REASONS = frozenset({"sign_in_failed", "rate_limit", "locked", "sha_mismatch", "stale_base", "invalid_flow",
                     "publish_refused", "stale_binding", "bind_refused", "denied", "csrf_invalid", "upstream_down", "flows_busy", "ok",
                     "user_created", "user_disabled", "user_enabled", "password_reset", "password_changed", "bootstrap_created",
                     "last_superuser", "role_denied", "invite_created", "invite_used", "invite_refused", "roles_changed",
                     "team_created", "team_assigned", "change_failed", "demo_posture",
                     "egress_refused", "transition_refused", "ground_pass", "ground_fail"})


class AuditWriter(Protocol):
    def write(self, actor: int | str | None, action: str, resource: str, outcome: str,
              call_id: str | None = None, reason: str | None = None) -> None: ...


class JsonlAudit:
    """One JSON line per event, sorted fields, RFC 3339 UTC. Raises when the row cannot be made durable."""

    def __init__(self, path: Path, clock):
        self.path, self.clock, self._lock = Path(path), clock, threading.Lock()

    def write(self, actor, action, resource, outcome, call_id=None, reason=None) -> None:
        if reason is not None and reason not in REASONS:
            raise ValueError("reason must be one of the closed codes")
        ts = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        line = json.dumps({"ts": ts, "actor": actor, "action": action, "resource": resource, "outcome": outcome,
                           "call_id": call_id, "reason": reason}, sort_keys=True, separators=(",", ":")) + "\n"
        with self._lock:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode())
                os.fsync(fd)
            finally:
                os.close(fd)
