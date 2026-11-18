"""One audited step: an attempt row before the change, an outcome row after. No attempt row, no change."""
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from synapse.audit import reasons
from synapse.audit.chain import AuditUnavailable
from synapse.audit.row import AuditEvent, SubjectRef

log = logging.getLogger("synapse.studio")


class StudioUnavailable(RuntimeError):
    """The audit chain cannot be written. Maps to 503; nothing changed."""


class _Writer(Protocol):
    def write(self, event: AuditEvent): ...


class Outcome:
    """Set inside the with-block. Without a call, the outcome is ok."""

    def __init__(self, rule_id: str):
        self.rule_id, self.decision, self.reason = rule_id, "ok", "ok"

    def ok(self, reason: str) -> None:
        self.decision, self.reason = "ok", reasons.check(reason)

    def refused(self, rule_id: str, reason: str) -> None:
        self.decision, self.rule_id, self.reason = "error", rule_id, reasons.check(reason)


class StudioAudit:
    def __init__(self, chain: _Writer, *, service: str = "studio"):
        if getattr(chain, "service", service) != service:
            raise ValueError("the chain belongs to another service")
        self.chain = chain

    @contextmanager
    def audited(self, action: str, *, ref: str | None, sha: str | None, subject: SubjectRef,
                call_id: str | None = None, rule_id: str = "P-SYS") -> Iterator[Outcome]:
        def event(kind: str, decision: str, rule: str, reason: str) -> AuditEvent:
            return AuditEvent(kind=kind, action=action, decision=decision, rule_id=rule, reason=reason, subject=subject,
                              call_id=call_id, ref=ref, sha=sha)

        try:
            self.chain.write(event("attempt", "allow", rule_id, "allowed"))
        except AuditUnavailable:
            raise StudioUnavailable("audit chain unavailable") from None
        out = Outcome(rule_id)
        try:
            yield out
        except BaseException:
            out.decision = "error"
            if out.reason == "ok":
                out.reason = "not permitted"
            self._outcome(event, out)
            raise
        self._outcome(event, out)

    def _outcome(self, event, out: Outcome) -> None:
        try:
            self.chain.write(event("outcome", out.decision, out.rule_id, out.reason))
        except AuditUnavailable:  # the change is already made; the attempt row records that it was tried
            log.error("studio outcome row not written")
