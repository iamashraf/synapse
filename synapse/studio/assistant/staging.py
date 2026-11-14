"""Proposals: the assistant stages a full body and a diff; only an admin's accept writes a draft, through the same
validators and the same revision check a human save uses. A gate request is staged; only the admin's confirm runs it.
Risk comes from lifecycle.risk_of over the bodies, never from anything the assistant says."""
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from synapse import specialists
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.flow import simulate
from synapse.flow.loader import FlowFormatError, load_text
from synapse.policy.model import Subject
from synapse.studio import lifecycle
from synapse.studio.api.errors import ApiError
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.tools import ToolContext, effective_allowed
from synapse.studio.blocks.common import BlockIssue, canonical_json, version_sha
from synapse.studio.blocks.tool import builtin_tooldefs
from synapse.studio.ops import Studio, _ref
from synapse.studio.store import MAX_BODY_BYTES, Draft, RevConflict, StoreError

MAX_FIX_ROUNDS = 3
GATEWAY = "staff-gateway"
Status = Literal["staged", "accepted", "rejected", "invalid"]


class Differ(Protocol):
    """Piece 36 supplies this (its `diff` and `Change`); not on this base. A diff is a JSON-safe dict whose
    "changes" list holds dicts that each carry a unique "id"."""

    def diff(self, base: dict, proposed: dict) -> dict: ...

    def apply(self, base: dict, diff: dict, change_ids: Sequence[str]) -> dict:
        """The base with only the chosen changes applied. Raises ValueError for an unknown or empty id list."""


class GateRunner(Protocol):
    """Piece 36's gate route logic (and piece 33's run_flow_gate behind it); not on this base."""

    def run(self, kind: str, name: str, version: str, *, confirm: bool, confirmed_by: str) -> dict: ...


@dataclass(frozen=True)
class Proposal:
    id: str
    session: str
    kind: str
    name: str
    base_rev: int | None
    diff: dict  # the differ's changes, plus "walk" for a flow
    risk: str  # "R0" or "R1", from code
    status: Status
    issues: tuple[BlockIssue, ...]

    @property
    def risk_raising(self) -> bool:
        return self.risk == "R1"

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "base_rev": self.base_rev, "diff": self.diff,
                "risk": self.risk, "risk_raising": self.risk_raising, "status": self.status,
                "issues": [{"code": i.code, "path": i.path[:40], "message": i.message[:80]} for i in self.issues]}


def _issues_json(issues) -> str:
    return json.dumps([[i.code, i.path, i.message] for i in issues])


class Staging:
    def __init__(self, studio: Studio, assistant: AssistantStore, differ: Differ, chain, *,
                 gate_runner: GateRunner | None = None):
        self.studio, self.assistant, self.differ, self.chain, self.runner = studio, assistant, differ, chain, gate_runner
        self.store = studio.store

    # -- the assistant's side: stages only

    def _base(self, kind: str, name: str, base_rev: int | None) -> dict:
        if base_rev is not None:
            d = self.store.get_draft(kind, name)
            if d is None:
                raise StoreError("not_found", "draft")
            if d.rev != base_rev:
                raise ApiError(412, "stale_revision", current_rev=d.rev)
            return d.body
        v = self.store.active_version(kind, name)
        return v.body if v else {}

    def _validate(self, kind: str, body: dict) -> list[BlockIssue]:
        check = self.studio.validators.get(kind)
        if check is None:
            return [BlockIssue("no_validator", "", "no validator for this kind")]  # fail closed
        return check(body, self.studio.activeset())

    def propose(self, ctx: ToolContext, kind: str, name: str, base_rev: int | None, body: dict) -> Proposal:
        if kind == "agent" and name in specialists.names() | {specialists.FRONT_DOOR} or kind == "tool" and name in builtin_tooldefs():
            raise StoreError("invalid", "built-in")
        if len(canonical_json(body)) > MAX_BODY_BYTES:
            raise StoreError("limit", "body over 64 KiB")
        db = self.store._db
        with self.store._lock:
            rounds = db.execute("SELECT count(*) FROM assistant_proposals WHERE session=? AND kind=? AND name=? "
                                "AND status='invalid'", (ctx.session.id, kind, name)).fetchone()[0]
        if rounds >= MAX_FIX_ROUNDS:
            raise StoreError("limit", "fix rounds")
        base = self._base(kind, name, base_rev)
        issues = self._validate(kind, body)
        diff = self.differ.diff(base, body)
        if kind == "flow" and not issues:
            diff["walk"] = self._walk(body)
        active = self.store.active_version(kind, name)
        risk = lifecycle.risk_of(kind, active.body if active else None, body)
        status: Status = "invalid" if issues else "staged"
        pid = "p" + secrets.token_hex(8)
        with self.store._lock:
            db.execute("INSERT INTO assistant_proposals (id, session, kind, name, base_rev, body, diff, risk, status, issues, "
                       "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (pid, ctx.session.id, kind, name, base_rev, canonical_json(body).decode(), canonical_json(diff).decode(),
                        risk, status, _issues_json(issues), self.store._now()))
        return Proposal(pid, ctx.session.id, kind, name, base_rev, diff, risk, status, tuple(issues))

    def _walk(self, body: dict) -> dict:
        try:
            doc = load_text(json.dumps(body), fmt="json")
        except FlowFormatError:
            return {"edges": 0, "edges_covered": 0, "issues": ["flow_format"]}
        w = simulate.walk(doc, self.studio.activeset().to_flow_catalogue())
        return {"edges": w.edges, "edges_covered": w.edges_covered, "issues": [i.code for i in w.issues]}

    def stage_gate_request(self, ctx: ToolContext, kind: str, name: str, version: str) -> dict:
        v = self.store.get_version(kind, name, version)
        if v is None:
            raise StoreError("not_found", "version")
        rid = "r" + secrets.token_hex(8)
        with self.store._lock:
            self.store._db.execute("INSERT INTO assistant_gate_requests (id, session, kind, name, version, version_sha, status, "
                                   "created_at) VALUES (?,?,?,?,?,?,'staged',?)",
                                   (rid, ctx.session.id, kind, name, version, v.sha256, self.store._now()))
        return {"id": rid, "status": "staged", "version_sha": v.sha256}

    # -- the admin's side

    def _row(self, table: str, cols: str, rid: str, subject: Subject):
        """A row of one of the admin's own sessions; anything else is 404."""
        with self.store._lock:
            r = self.store._db.execute(f"SELECT {cols}, s.user FROM {table} t JOIN assistant_sessions s ON s.id=t.session "
                                       "WHERE t.id=?", (rid,)).fetchone()
        if r is None or r[-1] != subject.user:
            raise ApiError(404, "not_found")
        return r[:-1]

    def _admin_only(self, subject: Subject) -> None:
        if subject.identity != GATEWAY:
            raise ApiError(403, "forbidden")  # the assistant's identity never accepts or confirms

    def _audit(self, subject: Subject, action: str, ref: str, sha: str, reason: str, rule: str) -> None:
        self.chain.write(AuditEvent(kind="outcome", action=action, decision="ok", rule_id=rule, reason=reason, ref=ref, sha=sha,
                                    subject=SubjectRef(identity=subject.identity, listener="internal", audience="control",
                                                       user=subject.user, role=subject.role)))

    def in_session(self, table: str, rid: str, sid: str, subject: Subject) -> bool:
        """True when the row is in this session and the session is the admin's own."""
        try:
            return self._row(table, "t.session", rid, subject)[0] == sid
        except ApiError:
            return False

    def proposals(self, subject: Subject, sid: str, pid: str | None = None) -> list[dict]:
        """The admin's own proposals of one session, as the console shows them. Risk is the stored, code-computed mark."""
        with self.store._lock:
            rows = self.store._db.execute(
                "SELECT t.id, t.kind, t.name, t.base_rev, t.diff, t.risk, t.status, t.issues FROM assistant_proposals t "
                "JOIN assistant_sessions s ON s.id=t.session WHERE t.session=? AND s.user=? AND (? IS NULL OR t.id=?) "
                "ORDER BY t.created_at, t.id", (sid, subject.user, pid, pid)).fetchall()
        return [{"id": r[0], "kind": r[1], "name": r[2], "base_rev": r[3], "diff": json.loads(r[4]), "risk": r[5],
                 "risk_raising": r[5] == "R1", "class": r[5], "status": r[6],
                 "issues": [{"code": c, "path": p[:40], "message": m[:80]} for c, p, m in json.loads(r[7])]} for r in rows]

    def accept(self, subject: Subject, proposal_id: str, change_ids: list[str], *, if_match_rev: int) -> Draft:
        self._admin_only(subject)
        kind, name, base_rev, diff_text, status, sid = self._row(
            "assistant_proposals", "t.kind, t.name, t.base_rev, t.diff, t.status, t.session", proposal_id, subject)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        diff = json.loads(diff_text)
        d = self.store.get_draft(kind, name)
        owner = subject.user if d is None or subject.user in d.editors else d.updated_by
        if not effective_allowed(subject, "draft.propose", {"created_by": owner}, now=self.studio.clock()):
            raise ApiError(403, "forbidden")
        if base_rev is not None and (d is None or d.rev != base_rev or if_match_rev != base_rev):
            raise ApiError(412, "stale_revision", current_rev=d.rev if d else 0)
        base = d.body if base_rev is not None else (self.store.active_version(kind, name) or _Empty).body
        try:
            body = self.differ.apply(base, diff, change_ids)
        except ValueError:
            raise ApiError(400, "bad_request") from None
        issues = self._validate(kind, body)
        if issues:
            raise ApiError(400, "validation_failed", tuple(issues))

        def write() -> Draft:
            if base_rev is None:
                saved = self.store.create_draft(kind, name, body, actor=subject.user)
            else:
                saved = self.store.put_draft(kind, name, body, expected_rev=base_rev, actor=subject.user)
            self.store._db.execute("UPDATE drafts SET proposed_by=? WHERE kind=? AND name=?", (sid, kind, name))
            self.store._db.execute("UPDATE assistant_proposals SET status='accepted' WHERE id=?", (proposal_id,))
            return saved

        try:
            saved = self.store.transaction(write)
        except RevConflict as e:
            raise ApiError(412, "stale_revision", current_rev=e.current_rev) from None
        except StoreError as e:
            if e.code == "exists":
                raise ApiError(409, "state_conflict") from None
            raise
        ref = _ref(kind, name, None)
        self._audit(subject, "studio.draft_save", ref, version_sha(body), "created" if base_rev is None else "updated", "P31")
        self._audit(subject, "studio.assistant_accept", ref, version_sha(diff), "ok", "P41")
        return saved

    def reject(self, subject: Subject, proposal_id: str) -> None:
        self._admin_only(subject)
        (status,) = self._row("assistant_proposals", "t.status", proposal_id, subject)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        with self.store._lock:
            self.store._db.execute("UPDATE assistant_proposals SET status='rejected' WHERE id=?", (proposal_id,))

    def confirm_gate_request(self, subject: Subject, request_id: str) -> dict:
        self._admin_only(subject)
        kind, name, version, sha, status = self._row(
            "assistant_gate_requests", "t.kind, t.name, t.version, t.version_sha, t.status", request_id, subject)
        v = self.store.get_version(kind, name, version)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        if v is None or v.sha256 != sha:
            raise ApiError(409, "stale_hash")
        if not effective_allowed(subject, "gate.request", {"created_by": v.created_by}, now=self.studio.clock()):
            raise ApiError(403, "forbidden")
        if self.runner is None:
            raise StoreError("state", "gate runner")
        with self.store._lock:  # claim the request first, so a second click cannot run it again
            self.store._db.execute("UPDATE assistant_gate_requests SET status='confirmed', confirmed_by=? WHERE id=?",
                                   (subject.user, request_id))
        return self.runner.run(kind, name, version, confirm=True, confirmed_by=subject.user)


class _Empty:
    body: dict[str, Any] = {}
