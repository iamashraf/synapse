"""Lifecycle operations. Each writes an attempt row first (no row, no change), then changes the store in one transaction,
then writes an outcome row. A refusal raises Refused with a fixed code and changes nothing."""
import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from synapse.audit.row import SubjectRef
from synapse.callstate.studiopin import PinError, pin_one
from synapse.flow import simulate
from synapse.flow.loader import FlowFormatError, load_text
from synapse.tiers import TIERS
from synapse.guard import mask_display
from synapse.studio import lifecycle
from synapse.studio.activeset import ActiveSet, Locked
from synapse.studio.agent_registry import frozen_complete
from synapse.studio.approval import MODES, ApprovalRow, Channel, Requirement, required_signers, satisfied
from synapse.studio.audit import StudioAudit
from synapse.studio.blocks.common import BlockIssue, canonical_json, version_sha
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.bundle import _MODELS
from synapse.studio.compose import compose_studio
from synapse.studio.store import Draft, Gate, RevConflict, Store, StoreError, Version, _check

Validators = Mapping[str, Callable[[dict, ActiveSet], list[BlockIssue]]]
PoolProvider = Callable[[], frozenset[str]]
GATE_STATUSES = ("queued", "running", "failed", "passed")
EVAL_TRIALS = 3
EVAL_LEASE = timedelta(minutes=30)  # a run is minutes; a worker silent this long has died
_CODE = re.compile(r"[a-z][a-z_]{0,39}")
_NEVER_AUTHOR = ("guardrail", "tool", "policy")
_SLOT = {"tool": "tools", "guardrail": "guardrails", "policy": "policies"}
_RULE = "P-SYS"  # the API layer owns the per-route rule ids
_REASON = {"hash": "stale hash", "gate_failed": "gate failed", "gate_stale": "stale hash", "revalidate": "validation failed",
           "invalid": "validation failed", "lock_stale": "stale hash", "self_approval": "self approval refused",
           "not_in_test": "not in test", "shared_impact_unseen": "impact not seen"}
_APPROVAL_REASON = {"self_approval": "self approval refused", "second_approver": "second approver required",
                    "second_signature": "second approver required", "shell_cosign": "cosign required",
                    "fresh_stepup": "step-up required", "hash_mismatch": "stale hash"}


PROPOSER = "improvement-loop"
PROPOSAL_LEASE = timedelta(minutes=10)  # one rewrite is a single model call; a worker silent this long has died


@dataclass(frozen=True)
class Actor:
    user: str
    role: str
    channel: Channel
    stepup_at: float | None


class Refused(Exception):
    """code: state, hash, gate_missing, gate_failed, gate_stale, approval, shared_impact_unseen, not_in_test, revalidate, lock_stale,
    invalid, self_approval, authors_unknown (a pre-v4 draft or version: copy it into a new draft first), not_permitted, lock_unresolved (a lock the bundle writer would refuse), in_use
    (retire of a block an active agent uses; `issues` lists the agents). `missing` carries the approval codes; `issues` the block issues."""

    def __init__(self, code: str, *, missing: tuple[str, ...] = (), issues: tuple[BlockIssue, ...] = ()):
        super().__init__(code)
        self.code, self.missing, self.issues = code, missing, issues

    @property
    def reason(self) -> str:
        if self.code == "approval":
            return next((_APPROVAL_REASON[m] for m in self.missing if m in _APPROVAL_REASON), "not permitted")
        return _REASON.get(self.code, "not permitted")


def _reason_code(code: str) -> str:
    if not _CODE.fullmatch(code):
        raise StoreError("invalid", "reason_code")
    return code


def _ref(kind: str, name: str, version: str | None) -> str:
    return f"{'flow' if kind == 'flow' else 'binding' if kind == 'binding' else 'block'}:{name}" + (f"@{version}" if version else "")


class Studio:
    def __init__(self, store: Store, audit: StudioAudit, validators: Validators, pool: PoolProvider,
                 activeset: Callable[[], ActiveSet], *, owner_os_user: str | None, mode: str = "second_person",
                 clock: Callable[[], float] = time.time, on_change: Callable[[], None] | None = None, agent_eval: bool = False):
        """on_change: run after every operation that committed (the bundle publisher). It must not raise."""
        if mode not in MODES:
            raise ValueError(f"unknown approval mode {mode!r}")
        self.store, self.audit, self.validators, self.pool = store, audit, validators, pool
        self.activeset, self.owner, self.mode, self.clock = activeset, owner_os_user, mode, clock
        self.on_change = on_change
        self.agent_eval = agent_eval  # an agent's gate waits for its model eval

    def check(self, kind: str, name: str, body: dict, active: ActiveSet) -> list[BlockIssue] | None:
        """The kind's validator (None: no validator, so fail closed). A binding is named by its line: a body naming another line
        is refused here, where the admin sees it, instead of being dropped by the bundle reader."""
        check = self.validators.get(kind)
        if check is None:
            return None
        issues = list(check(body, active))
        if kind == "binding" and isinstance(body, dict) and body.get("line") != name:
            issues.append(BlockIssue("line_mismatch", "line", "the line must be the binding's own name"))
        return issues


    def _run(self, action: str, ref: str, sha: str | None, subject: Actor, fn: Callable[[], Any],
             reason: str | Callable[[Any], str]) -> Any:
        who = SubjectRef(identity="owner-cli" if subject.channel == "shell" else "studio", listener="internal",
                         audience="control", user=subject.user, role=subject.role)
        with self.audit.audited(action, ref=ref, sha=sha, subject=who, rule_id=_RULE) as out:
            try:
                result = self.store.transaction(fn)
                if isinstance(result, Refused):  # a refusal that must keep what the transaction wrote
                    raise result
            except Refused as e:
                out.refused(_RULE, e.reason)
                raise
            except RevConflict:
                out.refused(_RULE, "stale revision")
                raise
            out.ok(reason(result) if callable(reason) else reason)
        if self.on_change is not None:  # after the outcome row: a publish failure never undoes or fails the change
            self.on_change()
        return result

    def _get(self, kind: str, name: str, version: str) -> Version:
        v = self.store.get_version(kind, name, version)
        if v is None:
            raise StoreError("not_found", f"{kind} {name} {version}")
        return v

    def _version_run(self, action: str, kind: str, name: str, version: str, subject: Actor, fn: Callable[[Version], Any],
                     reason: str | Callable[[Any], str]) -> Any:
        _check(kind, name, version)
        v = self.store.get_version(kind, name, version)
        return self._run(action, _ref(kind, name, version), v.sha256 if v else None, subject,
                         lambda: fn(self._get(kind, name, version)), reason)

    def _expect(self, v: Version, state: str) -> None:
        if v.state != state:
            raise Refused("state")

    def _intact(self, v: Version) -> None:
        if version_sha(v.body, v.locks) != v.sha256:
            raise Refused("hash")
        if not v.editors:  # pre-v4 row: its authors are unknown, so nobody can be shown to be someone else
            raise Refused("authors_unknown")

    def _gate(self, v: Version):
        g = self.store.get_gate(v.kind, v.name, v.version)
        if g is None or g.status in ("queued", "running"):
            raise Refused("gate_missing")
        if g.status != "passed":
            raise Refused("gate_failed")
        a = self.activeset()
        if g.version_sha != v.sha256 or (g.catalogue_sha256, g.floor_sha256, g.packs_sha256) != (
                a.catalogue_sha256, a.floor_sha256, a.packs_sha256):
            raise Refused("gate_stale")
        return g

    def _parent(self, v: Version) -> Version | None:
        """The active, enabled version. A retired or disabled one never counts: after a retire or a kill the next version
        is not compared with it (see `_rule`)."""
        cur = self.store.active_version(v.kind, v.name)
        return None if cur is None or cur.disabled else cur

    def _authors(self, v: Version) -> frozenset[str]:
        return frozenset(v.editors) | {v.created_by}

    def _is_rollback(self, v: Version) -> bool:
        """Made by a rollback, with exactly the body of a version that was live and then replaced (not retired or killed)."""
        t = next((t for t in self.store.transitions(v.kind, v.name) if t.version == v.version and t.op == "rollback"), None)
        old = self.store.get_version(v.kind, v.name, t.reason.removeprefix("rollback from ")) if t and t.reason else None
        return bool(old and old.sha256 == v.sha256 and old.state == "retired" and old.retired_reason == "superseded"
                    and not old.disabled)

    def _rule(self, v: Version):
        parent = self._parent(v)
        # re-activating after a retire or a kill: there is no live body to compare with, so it is high risk (else a
        # disable or retire followed by a loosened version would skip the second person) and the approver is never an author
        had_history = parent is None and self.store.had_history(v.kind, v.name, besides=v.version)
        if self._is_rollback(v):  # back to the version this one replaced: it was approved once, so the step-up is the control
            risk = lifecycle.risk_of_change("rollback")
        elif had_history:
            risk = lifecycle.risk_of_change(f"{v.kind}.after_disable")
        else:
            risk = lifecycle.risk_of(v.kind, parent.body if parent else None, v.body)
        rule = required_signers(risk, v.created_by, frozenset(self.pool()) - self._authors(v), self.mode)
        if v.kind in _NEVER_AUTHOR or had_history:  # the approver is never the author, at any risk class
            rule = replace(rule, needs=tuple((c, "other" if w in ("author", "any") and c == "browser" else w) for c, w in rule.needs))
        return rule

    def _requirement(self, v: Version, gate) -> Requirement:
        return satisfied(self._rule(v), self.store.approvals(v.kind, v.name, v.version), author=v.created_by,
                         owner_os_user=self.owner, version_sha=v.sha256, gate_sha=gate.report_sha, now=self.clock(),
                         authors=self._authors(v))

    def _move(self, v: Version, to: str, op: str, actor: str, reason: str | None) -> Version:
        if not lifecycle.can(v.state, to):
            raise Refused("state")
        self.store.add_transition(v.kind, v.name, v.version, v.state, to, op, actor, reason)
        return self.store.set_state(v.kind, v.name, v.version, to, reason if to == "retired" else None)


    def submit(self, kind: str, name: str, *, expected_rev: int, locks: dict | None = None, subject: Actor) -> Version:
        _check(kind, name)
        d = self.store.get_draft(kind, name)
        if kind == "flow" and locks is None and d is not None:
            locks = flow_locks(d.body, self.activeset())
        sha = version_sha(d.body, locks) if d else None

        def go():
            d = self.store.get_draft(kind, name)
            if d is None:
                raise StoreError("not_found", f"{kind} {name}")
            if d.rev != expected_rev:
                raise RevConflict(d.rev)
            return self._candidate(d, locks, subject, "submit", None)

        return self._run("studio.submit", _ref(kind, name, None), sha, subject, go, "submitted")

    def _candidate(self, d: Draft, locks: dict | None, subject: Actor, op: str, reason: str | None) -> Version | Refused:
        """The draft, validated, as a new candidate. Runs inside the caller's transaction; a returned Refused keeps the
        validation result it wrote."""
        if not d.editors:
            return Refused("authors_unknown")
        issues = self.check(d.kind, d.name, d.body, self.activeset())
        if issues is None:
            return Refused("invalid")  # fail closed: no validator, no candidate
        self.store.set_validation(d.kind, d.name, d.rev, {"ok": not issues, "issues": [
            {"code": i.code, "path": i.path, "message": i.message} for i in issues]})
        if issues:
            return Refused("invalid", issues=tuple(issues))
        parent = self.store.active_version(d.kind, d.name)
        v = self.store.add_version(d.kind, d.name, d.body, parent=parent.version if parent else None, locks=locks,
                                   compiled_sha256=None, actor=subject.user, editors=d.editors)
        self.store.add_transition(d.kind, d.name, v.version, None, "candidate", op, subject.user, reason)
        return v

    def propose(self, name: str, *, base_sha: str, prompt: dict, reason: str, subject: Actor) -> Version:
        """The live agent with new prompt fields, as a gated candidate. Everything else is copied from the live version
        here, so a proposer cannot change it, and no draft is touched. It never releases."""
        _check("agent", name)
        reason = " ".join(mask_display(reason).split())[:200]

        def go() -> Version:
            live = self.store.active_version("agent", name)
            if live is None or live.disabled:
                raise Refused("state")
            if live.sha256 != base_sha:
                raise Refused("hash")
            last = self.store.latest_version("agent", name)
            # one open proposal at a time: a person decides it first
            if prompt == live.body["prompt"] or (last.state == "candidate" and last.created_by == subject.user):
                raise Refused("state")
            body = {**live.body, "prompt": prompt}
            if issues := self.check("agent", name, body, self.activeset()):
                raise Refused("invalid", issues=tuple(issues))
            v = self.store.add_version("agent", name, body, parent=live.version, locks=live.locks, compiled_sha256=None,
                                       actor=subject.user, editors=(subject.user,))
            self.store.add_transition("agent", name, v.version, None, "candidate", "propose", subject.user, reason)
            return v

        v = self._run("studio.submit", _ref("agent", name, None), base_sha, subject, go, "submitted")
        self.run_gate("agent", name, v.version, subject=subject)
        return v

    def request_proposal(self, name: str, findings: list[str], *, subject: Actor) -> None:
        """Queue call findings for the improvement loop (studio-assistant claims them). Refused for an agent with no usable
        live version, while a request is open, or while the loop's last candidate waits for a person."""
        _check("agent", name)

        def go() -> None:
            live, last = self.store.active_version("agent", name), self.store.latest_version("agent", name)
            if live is None or live.disabled or (last.state == "candidate" and last.created_by == PROPOSER):
                raise Refused("state")
            lapsed = (self.store._clock() - PROPOSAL_LEASE).isoformat()
            if not self.store.put_proposal_request(name, findings, subject.user, lapsed):
                raise Refused("state")

        self._run("studio.propose_request", _ref("agent", name, None), None, subject, go, "job queued")

    def claim_proposal(self, *, subject: Actor) -> dict | None:
        lapsed = (self.store._clock() - PROPOSAL_LEASE).isoformat()
        got = self.store.claim_proposal_request(lapsed)
        if got is None:
            return None
        self._run("studio.propose_request", _ref("agent", got[0], None), None, subject, lambda: None, "job claimed")
        return {"name": got[0], "findings": got[1]}

    def finish_proposal(self, name: str, ok: bool, *, subject: Actor) -> None:
        def go() -> None:
            if not self.store.finish_proposal_request(name, "done" if ok else "failed"):
                raise Refused("state")

        self._run("studio.propose_request", _ref("agent", name, None), None, subject, go, "job done" if ok else "job unavailable")

    def set_gate(self, kind: str, name: str, version: str, *, status: str, report_sha: str, report: dict,
                 subject: Actor) -> None:
        if status not in GATE_STATUSES:
            raise StoreError("invalid", "status")

        def go(v: Version) -> None:
            self._expect(v, "candidate")
            if not isinstance(report, dict) or hashlib.sha256(canonical_json(report)).hexdigest() != report_sha:
                raise Refused("hash")
            self.store.put_gate(kind, name, version, status=status, version_sha=v.sha256, report_sha=report_sha,
                                report=report, catalogue_sha256=report.get("catalogue_sha256"),
                                floor_sha256=report.get("floor_sha256"), packs_sha256=report.get("packs_sha256"))
            if status in ("passed", "failed"):
                self.store.add_transition(kind, name, version, "candidate", "candidate", "gate", subject.user, status)

        self._version_run("studio.gate", kind, name, version, subject, go,
                          {"passed": "gate passed", "failed": "gate failed"}.get(status, "updated"))

    def approve(self, kind: str, name: str, version: str, *, subject: Actor) -> Requirement:
        def go(v: Version) -> Requirement:
            self._expect(v, "candidate")
            if subject.channel != "browser":
                raise Refused("not_permitted")
            self._intact(v)
            g = self._gate(v)
            if subject.user in self._authors(v) and not any(n in (("browser", "author"), ("browser", "any"))
                                                         for n in self._rule(v).needs):
                raise Refused("self_approval")
            self.store.add_approval(kind, name, version, ApprovalRow(subject.user, "browser", "approve", self.clock(),
                                                                     subject.stepup_at, v.sha256, g.report_sha))
            self.store.add_transition(kind, name, version, "candidate", "candidate", "approve", subject.user, None)
            return self._requirement(v, g)

        return self._version_run("studio.approve", kind, name, version, subject, go, "approved")

    def approval(self, v: Version, viewer: str) -> dict:
        """What the release rule needs for this version and what it still lacks, from the rows as they are; `mine` is
        whether the viewer is one of its authors (who may not be the second person). A read: nothing is written."""
        rule, g = self._rule(v), self.store.get_gate(v.kind, v.name, v.version)
        req = satisfied(rule, self.store.approvals(v.kind, v.name, v.version), author=v.created_by, owner_os_user=self.owner,
                        version_sha=v.sha256, gate_sha=g.report_sha if g else None, now=self.clock(), authors=self._authors(v))
        return {"needed": bool(rule.needs), "ok": req.ok, "missing": list(req.missing), "mine": viewer in self._authors(v)}

    def cosign(self, kind: str, name: str, version: str, *, sha: str, subject: Actor) -> Requirement:
        def go(v: Version) -> Requirement:
            self._expect(v, "candidate")
            if subject.channel != "shell" or self.owner is None or subject.user != self.owner:
                raise Refused("not_permitted")
            if sha != v.sha256:
                raise Refused("hash")
            self._intact(v)
            g = self._gate(v)
            self.store.add_approval(kind, name, version, ApprovalRow(subject.user, "shell", "approve", self.clock(),
                                                                     None, v.sha256, g.report_sha))
            return self._requirement(v, g)

        return self._version_run("studio.approve", kind, name, version, subject, go, "approved")

    def reject(self, kind: str, name: str, version: str, *, reason_code: str, subject: Actor, note: str = "") -> Version:
        _reason_code(reason_code)
        note = " ".join(mask_display(note).split())[:200]
        reason = f"{reason_code}: {note}" if note else reason_code

        def go(v: Version) -> Version:
            self._expect(v, "candidate")
            g = self.store.get_gate(kind, name, version)
            self.store.add_approval(kind, name, version, ApprovalRow(subject.user, subject.channel, "reject", self.clock(),
                                                                     subject.stepup_at, v.sha256, g.report_sha if g else None))
            out = self._move(v, "rejected", "reject", subject.user, reason)
            self.store.meta_incr("desired_seq")  # a rejected version leaves test and canary
            return out

        return self._version_run("studio.reject", kind, name, version, subject, go, "rejected")

    def run_gate(self, kind: str, name: str, version: str, *, subject: Actor) -> Gate:
        """The deterministic gate: code only, no model, no network. Every check runs against the active set of now; the
        report is bound to that set's hashes, so a later change makes it stale. With `agent_eval` on, an agent with
        scenarios that passes the checks is left queued: finish_eval decides. Else the model tier is recorded not_run."""
        v = self._get(kind, name, version)
        a = self.activeset()
        found = [("validate", self.check(kind, name, v.body, a) == [])]
        if kind == "flow":
            found.append(("walk", _walk_ok(v.body, a)))
        if kind == "agent":  # validate_agent does not compose: the composer runs here for the frozen blocks
            found.append(("frozen", _frozen_ok(v.body, a)))
        found.append(("locks", _passes(lambda: self._locks_current(v))))
        if kind in _SLOT:
            found.append(("supersede", _passes(lambda: self._supersede_check(v, subject.user, dry=True))))
        passed = all(ok for _, ok in found)
        queue = self.agent_eval and kind == "agent" and passed and bool(v.body.get("scenarios"))
        report = {"checks": [{"id": i, "ok": ok} for i, ok in found], "model_eval": "queued" if queue else "not_run",
                  "catalogue_sha256": a.catalogue_sha256, "floor_sha256": a.floor_sha256, "packs_sha256": a.packs_sha256,
                  "version_sha": v.sha256}
        if queue and (rows := self._parent_scenarios(v)) is not None:
            queue, report = False, {**report, "model_eval": "passed", "scenarios": rows}
        self._put_report(kind, name, version, "queued" if queue else "passed" if passed else "failed", report, subject)
        return self.store.get_gate(kind, name, version)

    def _parent_scenarios(self, v: Version) -> list | None:
        """The live version's passed eval rows, when this one differs from it only in `performance`: the model sees nothing
        new, so nothing is paid for twice. New success criteria are judged from the next real eval."""
        def behaviour(body: dict) -> dict:  # normalised: a form's `performance: null` or empty tags are no change
            return AgentDef.model_validate(body).model_dump(mode="json", exclude={"performance"})

        cur = self.store.active_version("agent", v.name)
        g = cur and self.store.get_gate("agent", v.name, cur.version)
        if not g or g.report.get("model_eval") != "passed" or cur.locks != v.locks or behaviour(cur.body) != behaviour(v.body):
            return None
        return g.report.get("scenarios")

    def _put_report(self, kind: str, name: str, version: str, status: str, report: dict, subject: Actor) -> None:
        self.set_gate(kind, name, version, status=status, report_sha=hashlib.sha256(canonical_json(report)).hexdigest(),
                      report=report, subject=subject)

    def claim_eval(self, *, subject: Actor) -> dict | None:
        """The oldest waiting model eval, marked running, with the candidate pinned as a call would pin it."""
        # shortcut: select then mark, not atomic; one eval worker. Use a claiming UPDATE before running two.
        lapsed = (self.store._clock() - EVAL_LEASE).isoformat()
        for name, version in self.store.waiting_agent_gates(lapsed):
            v = self.store.get_version("agent", name, version)
            if v is None or v.state != "candidate":
                continue
            report = self.store.get_gate("agent", name, version).report
            try:
                record = pin_one(name, version, AgentDef.model_validate(v.body), self.activeset())
            except (PinError, KeyError, ValueError):
                self._put_report("agent", name, version, "failed", {**report, "model_eval": "unpinnable"}, subject)
                continue
            self._put_report("agent", name, version, "running", report, subject)
            return {"name": name, "version": version, "record": record}
        return None

    def finish_eval(self, name: str, version: str, results: dict[str, list[bool]] | None, *, subject: Actor) -> None:
        """Pass only when every scenario of the candidate has EVAL_TRIALS trials and all of them passed. No results: the
        run itself broke, so the gate fails now and can be run again."""
        v, g = self._get("agent", name, version), self.store.get_gate("agent", name, version)
        if g is None or g.status != "running" or g.version_sha != v.sha256:
            raise Refused("state")
        if results is None:
            return self._put_report("agent", name, version, "failed", {**g.report, "model_eval": "error"}, subject)
        rows = [{"id": s["id"], "trials": len(got), "passes": sum(got), "pass3": len(got) == EVAL_TRIALS and all(got)}
                for s in v.body["scenarios"] for got in [results.get(s["id"], [])]]
        status = "passed" if all(r["pass3"] for r in rows) else "failed"
        self._put_report("agent", name, version, status, {**g.report, "model_eval": status, "scenarios": rows}, subject)

    def promote_test(self, kind: str, name: str, version: str, *, sha: str, subject: Actor) -> Version:
        """Point the test environment at this candidate: its gate passed for this sha and is still fresh."""
        def go(v: Version) -> Version:
            self._expect(v, "candidate")
            if sha != v.sha256:
                raise Refused("hash")
            self._intact(v)
            self._gate(v)
            self.store.set_test_pointer(kind, name, version, v.sha256, actor=subject.user)
            self.store.add_transition(kind, name, version, "candidate", "candidate", "promote_test", subject.user, None)
            self.store.meta_incr("desired_seq")  # call-state reads the pointer from the bundle
            return v

        return self._version_run("studio.promote_test", kind, name, version, subject, go, "promoted to test")

    def promote_canary(self, kind: str, name: str, version: str, *, sha: str, share: int, subject: Actor,
                       calls: list[str] = ()) -> Version:
        """Split real calls between live and this agent candidate. It reaches callers, so it passes what going live
        passes. A share of 0 with no listed call stops the split, whatever the gate says by now."""
        def go(v: Version) -> Version:
            self._expect(v, "candidate")
            if kind != "agent":
                raise Refused("state")  # only an agent version is picked per call
            if sha != v.sha256:
                raise Refused("hash")
            if share or calls:
                self._checks(v, subject.user)
            self.store.set_canary(kind, name, version, v.sha256, share=share, calls=list(calls), actor=subject.user)
            self.store.add_transition(kind, name, version, "candidate", "candidate", "promote_canary", subject.user,
                                      f"share {share}")
            self.store.meta_incr("desired_seq")
            return v

        return self._version_run("studio.promote_canary", kind, name, version, subject, go, "updated")

    def activate(self, kind: str, name: str, version: str, *, sha: str, subject: Actor) -> Version:
        """Promote to live. The version must be the one in test, with its gate still fresh."""
        def go(v: Version) -> Version:
            self._expect(v, "candidate")
            if sha != v.sha256:
                raise Refused("hash")
            self._checks(v, subject.user)
            cur = self.store.active_version(kind, name)
            if cur:
                self._move(cur, "retired", "supersede", subject.user, "superseded")
            out = self._move(v, "active", "activate", subject.user, None)
            self.store.meta_incr("desired_seq")
            return out

        return self._version_run("studio.activate", kind, name, version, subject, go, "activated")

    def _checks(self, v: Version, actor: str) -> None:
        """Everything an activation must pass, in this order; raises Refused. The release rule (mode second_person):
        a high-risk version also needs an approval by a second person, never an author; a low-risk one needs none."""
        self._intact(v)
        g = self._gate(v)
        t = self.store.test_pointer(v.kind, v.name)
        if t is None or (t.version, t.sha256) != (v.version, v.sha256):
            raise Refused("not_in_test")
        if v.kind == "agent" and actor not in self.store.impact_seen(v.kind, v.name, v.version):
            raise Refused("shared_impact_unseen")
        if self.check(v.kind, v.name, v.body, self.activeset()) != []:
            raise Refused("revalidate")
        self._locks_current(v)
        req = self._requirement(v, g)  # the people step last, before the supersede check writes regate rows
        if not req.ok:
            raise Refused("approval", missing=req.missing)
        self._supersede_check(v, actor)

    def _supersede_check(self, v: Version, actor: str, *, dry: bool = False) -> None:
        """A new tool, guardrail or policy version must leave every active agent that uses it valid. An agent whose only
        issue is a raised tool tier stays active (the stricter tier is what the runtime enforces) and is marked for a
        new gate with a `regate` transition; any other issue refuses with in_use, naming the agents. dry: the in_use
        check only, nothing written (the gate's dry run)."""
        slot = _SLOT.get(v.kind)
        if slot is None:
            return
        users = self._users(v.kind, v.name)
        if not users and v.kind != "tool":
            return
        a = self.activeset()
        if users:
            a = replace(a, **{slot: {**getattr(a, slot), v.name: (Locked(v.name, v.version, v.sha256),
                                                                  _MODELS[v.kind].model_validate(v.body))}})
        bad, regate = [], []
        for n in users:
            agent = self.store.active_version("agent", n)
            codes = {i.code for i in self.validators["agent"](agent.body, a)}
            if codes - {"entry_tier_below_grants"}:
                bad.append(n)
            elif codes:
                regate.append(agent)
        if bad:
            raise Refused("in_use", issues=tuple(BlockIssue("in_use", f"agent:{n}", "the new version breaks this active agent") for n in bad))
        if dry:
            return
        old = self.store.active_version(v.kind, v.name)
        floor = self._tier_floor(v)  # a flow that locks the tool below the new min_tier is flagged even with no agent flagged
        if not regate and floor is None:
            return
        flagged = {("agent", x.name, x.version): x for x in regate}
        while True:
            reduced = replace(a, agents={n: p for n, p in a.agents.items() if ("agent", n, p[0].version) not in flagged},
                              templates={n: p for n, p in a.templates.items() if ("template", n, p[0].version) not in flagged})
            more = {}
            for x in self.store.all_active():
                if (x.kind, x.name, x.version) in flagged or x.kind not in ("template", "flow"):
                    continue
                if x.kind == "template":
                    hit = bool(regate) and bool(self.validators["template"](x.body, reduced))
                else:
                    hit = any((k.partition(":")[0], k.partition(":")[2], lk.get("version")) in flagged
                              or old and (k, lk.get("version")) == (f"{old.kind}:{old.name}", old.version)
                              or floor is not None and k == f"tool:{v.name}" and self._tier_below(lk.get("version"), v.name, floor)
                              for k, lk in (x.locks or {}).items() if isinstance(lk, dict))
                if hit:
                    more[(x.kind, x.name, x.version)] = x
            if not more:
                break
            flagged.update(more)
        for x in flagged.values():  # inactive in the bundle until a NEW version of it is activated
            self.store.set_regate(x.kind, x.name, x.version, True)
            self.store.add_transition(x.kind, x.name, x.version, "active", "active", "regate", actor,
                                      f"{v.kind}:{v.name}@{v.version}")

    def _tier_floor(self, v: Version) -> int | None:
        """The new tool's min_tier rank when this supersede raises it over the active (or built-in) one, else None."""
        if v.kind != "tool":
            return None
        old = self.store.active_version("tool", v.name)
        before = self._tier_of(v.name, old.version if old else "v000")
        new = self._tier_of(v.name, v.version, v)
        return new if before is not None and new > before else None

    def _tier_of(self, name: str, version: Any, v: Version | None = None) -> int | None:
        """Rank of a tool version's min_tier: v000 is the built-in; a version that does not resolve is None."""
        try:
            if version == "v000":
                return TIERS.index(self.activeset().tools[name][1].config.min_tier)
            return TIERS.index((v or self.store.get_version("tool", name, version)).body["config"]["min_tier"])
        except (KeyError, TypeError, ValueError, AttributeError, StoreError):
            return None

    def _tier_below(self, version: Any, name: str, floor: int) -> bool:
        r = self._tier_of(name, version)
        return r is not None and r < floor

    def _locks_current(self, v: Version) -> None:
        for key, lock in (v.locks or {}).items():
            kind, _, name = key.partition(":")
            if kind not in _MODELS:  # the bundle writer holds only block locks: a flow or binding lock would stop every publish
                raise Refused("lock_unresolved")
            try:
                ver, sha = lock["version"], lock["sha256"]
                cur = self.store.active_version(kind, name)
            except (KeyError, TypeError, StoreError):
                raise Refused("lock_stale") from None
            builtin = self.activeset().tools.get(name) if kind == "tool" and ver == "v000" else None
            if not (cur and (cur.version, cur.sha256) == (ver, sha) or builtin and builtin[0].sha256 == sha):
                raise Refused("lock_stale")

    def rollback_candidate(self, kind: str, name: str, from_version: str, *, subject: Actor) -> Version:
        """Rollback is a new candidate from an older version's body and locks, through the normal draft, gate and
        promote path. Nothing restores an old version in place; the watcher only kills. With no draft, one is made."""
        old = self._get(kind, name, from_version)
        also = (old.created_by, *old.editors)

        def go():
            d = self.store.get_draft(kind, name)
            d = (self.store.put_draft(kind, name, old.body, expected_rev=d.rev, actor=subject.user, also_editors=also) if d
                 else self.store.create_draft(kind, name, old.body, actor=subject.user, reopen=True, also_editors=also))
            out = self._candidate(d, old.locks, subject, "rollback", f"rollback from {from_version}")
            if isinstance(out, Refused):  # raised, not returned: the working draft is not overwritten by a refused rollback
                raise out
            return out

        return self._run("studio.rollback", _ref(kind, name, None), old.sha256, subject, go, "rolled back")

    def _users(self, kind: str, name: str) -> list[str]:
        """Active agents that name this tool (grants), guardrail or policy: retiring it would break their bundle."""
        field = {"tool": "grants", "guardrail": "guardrail", "policy": "policies"}.get(kind)
        refs = lambda a: a.body.get(field) if isinstance(a.body.get(field), list) else [a.body.get(field)]  # noqa: E731
        return [a.name for a in self.store.all_active() if field and a.kind == "agent" and name in refs(a)]

    def _unused(self, kind: str, name: str) -> None:
        if users := self._users(kind, name):
            raise Refused("in_use", issues=tuple(BlockIssue("in_use", f"agent:{n}", "an active agent uses this block") for n in users))

    def retire(self, kind: str, name: str, version: str, *, sha: str, reason_code: str, subject: Actor) -> Version:
        _reason_code(reason_code)

        def go(v: Version) -> Version:
            self._expect(v, "active")
            if sha != v.sha256:
                raise Refused("hash")
            self._unused(kind, name)
            out = self._move(v, "retired", "retire", subject.user, "retired")
            self.store.meta_incr("desired_seq")
            return out

        return self._version_run("studio.retire", kind, name, version, subject, go, "retired")

    def disable(self, kind: str, name: str, version: str, *, sha: str, reason_code: str, subject: Actor) -> Version:
        _reason_code(reason_code)

        def go(v: Version) -> Version:
            self._expect(v, "active")
            if sha != v.sha256:
                raise Refused("hash")
            if kind == "tool":  # in an emergency the kill switch stops it; other kinds may be disabled while in use
                self._unused(kind, name)
            self.store.add_transition(kind, name, version, "active", "active", "disable", subject.user, reason_code)
            out = self.store.set_disabled(kind, name, version)
            self.store.meta_incr("desired_seq")
            return out

        return self._version_run("studio.disable", kind, name, version, subject, go, "disabled")

    def kill_switch(self, on: bool, *, reason_code: str, subject: Actor) -> None:
        _reason_code(reason_code)

        def go() -> None:
            self.store.meta_set("kill_switch", "1" if on else "0")
            self.store.meta_set("kill_switch_reason", reason_code)
            self.store.meta_incr("desired_seq")

        self._run("studio.kill_switch", "bundle:kill_switch", None, subject, go,
                  "kill switch on" if on else "kill switch off")


def _passes(fn: Callable[[], None]) -> bool:
    try:
        fn()
    except Refused:
        return False
    return True


def _walk_ok(body: dict, a: ActiveSet) -> bool:
    """Every edge of the flow is crossed by some path from start, with no issue."""
    try:
        w = simulate.walk(load_text(json.dumps(body), fmt="json"), a.to_flow_catalogue())
    except (FlowFormatError, ValueError, RecursionError):
        return False
    return w.edges_covered == w.edges and not w.issues


def _frozen_ok(body: dict, a: ActiveSet) -> bool:
    """The composer builds the prompt and every required frozen block is in it."""
    try:
        return frozen_complete(compose_studio(AgentDef.model_validate(body), {n: td for n, (_, td) in a.tools.items()}).raw)
    except (ValueError, KeyError, TypeError):
        return False


def flow_locks(body: dict, a: ActiveSet) -> dict | None:
    """The studio agents a flow's agent steps name, locked at their active version with their tools, guardrail and
    policies (ActiveSet.lock). None when it names none: a flow of built-in agents carries no locks."""
    steps = body.get("steps") if isinstance(body, dict) else None
    named = {s.get("agent") for s in steps.values() if isinstance(s, dict) and s.get("type") == "agent"} if isinstance(steps, dict) else set()
    studio = sorted(n for n in named if isinstance(n, str) and n in a.agents)
    if not studio:
        return None
    return {k: {"version": lk.version, "sha256": lk.sha256} for k, lk in a.lock(studio).items()}
