"""Audit adapter for the recovery gate: one row per decision or outcome, on the shared HMAC chain."""
import json
import logging

from synapse.audit.chain import Chain
from synapse.audit.row import AuditEvent, SubjectRef

log = logging.getLogger("synapse.recovery")

_KIND = {"allow": "decision", "deny": "decision", "ok": "outcome", "error": "outcome"}


def record(chain: Chain, decision: str, service: str, reason: str, peer: str, trace_id: str) -> int:
    """Write one row and return its number. `reason` is a registered template, never free text."""
    row = chain.write(AuditEvent(kind=_KIND[decision], action="recovery.recover", decision=decision, rule_id="P-REC",
                                 reason=reason, subject=SubjectRef(identity=peer), resource=f"svc:{service}"))
    log.info(json.dumps({"trace_id": trace_id, "audit_row": row.seq}))
    return row.seq
