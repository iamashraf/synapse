"""Audit trail seam: one writer interface. The HMAC-chained audit library replaces JsonlAudit later.

JsonlAudit is NOT tamper-evident (no chain, no ordering or completeness proof): demo only, never for real customer data.
Keep its file on a persistent volume in a 0700 directory (created so here) and set max_bytes to rotate it.
Follow-up: route tool-call rows through the HMAC chain.

Rows have no free-text field: `reason` is a code from a closed set. `actor` is a user id, or None when the user
is unknown (a failed sign-in never records the typed name, a hash of it or a source address).
"""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

REASONS = frozenset({"sign_in_failed", "live_view", "rate_limit", "locked", "sha_mismatch", "stale_base", "invalid_flow",
                     "publish_refused", "stale_binding", "bind_refused", "number_taken", "denied", "csrf_invalid", "upstream_down", "flows_busy", "ok",
                     "user_created", "user_disabled", "user_enabled", "password_reset", "password_changed", "bootstrap_created",
                     "last_superuser", "role_denied", "invite_created", "invite_used", "invite_refused", "roles_changed",
                     "team_created", "team_assigned", "change_failed", "demo_posture", "citation_mandatory", "sampling_unsupported",
                     "egress_refused", "transition_refused", "ground_pass", "ground_fail",
                     "tool_ok", "tool_inactive", "tool_state_unreadable", "tool_bad_params", "tool_failed",
                     "tool_tier", "tool_cap", "tool_denied", "tool_config_invalid", "tool_not_in_step", "tool_no_flow",
                     "tool_unavailable", "tool_breaker_open", "tool_bad_shape", "tool_gate_unavailable",
                     "output_filtered", "first_token_deadline", "model_failed",  # the worker's turn faults (workers/common.py)
                     "context_budget", "context_overflow", "context_limit", "summary_failed", "summary_withheld",  # workers/compaction.py
                     "engine_direct", "engine_langgraph", "graph_mismatch", "graph_failed",  # the worker's flow engine (workers/flow_*.py)
                     "transferred",  # a desk transfer
                     "forgotten", "partial_memory", "partial_voiceprint", "refused", "call_state_unavailable",
                     "unlocked", "was_not_locked",  # customer lock routes
                     "own_call_unlock", "own_call_score",  # separation of duties
                     "ingested", "approved", "rejected", "outcome unknown", "write failed",  # document routes, as the knowledge service answers
                     "invalid name", "unsupported type", "too large", "too many pages", "archive too large", "encrypted", "corrupt",
                     "invalid document", "already exists", "not found",
                     "withdrawn", "in use", "rollback failed",  # the document withdraw route
                     "superseded",  # an approve that names a new edition withdraws the old one
                     "reviewed",  # the answer review route
                     "200", "201", "202", "400", "401", "403", "404", "409", "412", "413", "415", "422", "428", "429", "500", "502", "503"})


class AuditWriter(Protocol):
    def write(self, actor: int | str | None, action: str, resource: str, outcome: str,
              call_id: str | None = None, reason: str | None = None, role: str | None = None) -> None: ...


class JsonlAudit:
    """One JSON line per event, sorted fields, RFC 3339 UTC. Raises when the row cannot be made durable."""

    def __init__(self, path: Path, clock, max_bytes: int | None = None):
        self.path, self.clock, self.max_bytes, self._lock = Path(path), clock, max_bytes, threading.Lock()

    def write(self, actor, action, resource, outcome, call_id=None, reason=None, role=None) -> None:
        if reason is not None and reason not in REASONS:
            raise ValueError("reason must be one of the closed codes")
        ts = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        row = {"ts": ts, "actor": actor, "action": action, "resource": resource, "outcome": outcome, "call_id": call_id, "reason": reason}
        if role:  # the acting user's role when the route is a staff step; absent on older rows
            row["role"] = role
        line = json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
        with self._lock:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # a directory made here is owner-only
            if self.max_bytes and self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))  # shortcut: one old file kept, so at most 2x max_bytes on disk
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode())
                os.fsync(fd)
            finally:
                os.close(fd)
