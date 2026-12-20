"""Audit adapter for the recovery gate: one row per decision or outcome, on the shared HMAC chain."""
from synapse.audit.chain import Chain
from synapse.audit.row import AuditEvent, SubjectRef

_KIND = {"allow": "decision", "deny": "decision", "ok": "outcome", "error": "outcome"}


def record(chain: Chain, decision: str, service: str, reason: str, peer: str, trace_id: str | None) -> int:
    """Write one row and return its number. `reason` is a registered template, never free text.
    `trace_id` (the client's 32-hex W3C trace id, or None) is stored in the row's `call_id` field."""
    row = chain.write(AuditEvent(kind=_KIND[decision], action="recovery.recover", decision=decision, rule_id="P-REC",
                                 reason=reason, subject=SubjectRef(identity=peer), resource=f"svc:{service}", call_id=trace_id))
    return row.seq
