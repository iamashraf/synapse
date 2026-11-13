"""Audit trail seam: one writer interface. The HMAC-chained audit library replaces JsonlAudit later."""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol


class AuditWriter(Protocol):
    def write(self, actor: str, action: str, resource: str, outcome: str,
              call_id: str | None = None, detail: dict | None = None) -> None: ...


class JsonlAudit:
    """One JSON line per event, sorted fields, RFC 3339 UTC. Callers must never pass secrets."""

    def __init__(self, path: Path, clock):
        self.path, self.clock, self._lock = Path(path), clock, threading.Lock()

    def write(self, actor, action, resource, outcome, call_id=None, detail=None) -> None:
        ts = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        line = json.dumps({"ts": ts, "actor": actor, "action": action, "resource": resource, "outcome": outcome,
                           "call_id": call_id, "detail": detail}, sort_keys=True, separators=(",", ":")) + "\n"
        with self._lock:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode())
                os.fsync(fd)
            finally:
                os.close(fd)
