"""Proposals: the assistant stages a full body and a diff; only an admin's accept writes a draft, through the same
validators and the same revision check a human save uses. A gate request is staged; only the admin's confirm runs it.
Risk comes from lifecycle.risk_of over the bodies, never from anything the assistant says."""
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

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
from synapse.studio.ops import Actor, Refused, Studio, _ref
from synapse.studio.store import MAX_BODY_BYTES, Draft, RevConflict, StoreError

MAX_FIX_ROUNDS = 3
GATEWAY = "staff-gateway"
Status = Literal["staged", "accepted", "rejected", "invalid"]


def _walk(base: dict, new: dict, prefix: str, out: list[dict]) -> None:
    for k in sorted(base.keys() | new.keys()):
        path = f"{prefix}{k}"
        if k not in base:
            out.append({"path": path, "op": "add", "before": None, "after": new[k]})
        elif k not in new:
            out.append({"path": path, "op": "remove", "before": base[k], "after": None})
        elif isinstance(base[k], dict) and isinstance(new[k], dict):
            _walk(base[k], new[k], path + ".", out)
        elif base[k] != new[k]:  # a list or a scalar changes as one unit
            out.append({"path": path, "op": "replace", "before": base[k], "after": new[k]})


def diff_bodies(base: dict, new: dict) -> dict:
    """The structural difference of two bodies: one change per differing key, nested dicts walked, lists and scalars whole.
    Ids are c0, c1, ... in path order, so the same two bodies always give the same ids. Pure code: nothing a model says."""
    changes: list[dict] = []
    _walk(base, new, "", changes)
    return {"changes": [{"id": f"c{i}", **c} for i, c in enumerate(changes)]}


def apply_changes(base: dict, changes: Sequence[dict], change_ids: Sequence[str]) -> dict:
    """A copy of base with only the chosen changes applied. ValueError for none, a repeated id or an unknown id."""
    known = {c["id"]: c for c in changes}
    if not change_ids or len(set(change_ids)) != len(change_ids) or set(change_ids) - known.keys():
        raise ValueError("change ids")
    out = json.loads(json.dumps(base))
    for cid in change_ids:
        c = known[cid]
        *parents, leaf = c["path"].split(".")
        node = out
        for k in parents:
            node = node.setdefault(k, {})
            if not isinstance(node, dict):
                raise ValueError("path")
        if c["op"] == "remove":
            node.pop(leaf, None)
        else:
            node[leaf] = json.loads(json.dumps(c["after"]))
    return out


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
    def __init__(self, studio: Studio, assistant: AssistantStore, chain):
        self.studio, self.assistant, self.chain = studio, assistant, chain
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
        diff = diff_bodies(base, body)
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

    def stage_gate_request(self, ctx: ToolContext, kind: str, name: str) -> dict:
        """Stages "submit this draft as a candidate" at its current revision and content. Nothing runs."""
        d = self.store.get_draft(kind, name)
        if d is None:
            raise StoreError("not_found", "draft")
        rid, sha = "r" + secrets.token_hex(8), version_sha(d.body)
        with self.store._lock:
            self.store._db.execute("INSERT INTO assistant_gate_requests (id, session, kind, name, rev, draft_sha, status, "
                                   "created_at) VALUES (?,?,?,?,?,?,'staged',?)",
                                   (rid, ctx.session.id, kind, name, d.rev, sha, self.store._now()))
        return {"id": rid, "status": "staged", "rev": d.rev, "draft_sha": sha}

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
            body = apply_changes(base, diff["changes"], change_ids)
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
        """The admin's confirm click: submits the staged draft through ops.submit as the admin (never the assistant).
        The gate run, the approvals and the activation stay with the runner and staff."""
        self._admin_only(subject)
        kind, name, rev, sha, status = self._row("assistant_gate_requests", "t.kind, t.name, t.rev, t.draft_sha, t.status",
                                                 request_id, subject)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        d = self.store.get_draft(kind, name)
        if d is None or d.rev != rev or version_sha(d.body) != sha:
            raise ApiError(409, "stale_hash")  # the draft is not what the admin was shown
        owner = subject.user if subject.user in d.editors else d.updated_by
        if not effective_allowed(subject, "gate.request", {"created_by": owner}, now=self.studio.clock()):
            raise ApiError(403, "forbidden")
        with self.store._lock:  # claim the request first, so a second click cannot submit again
            claimed = self.store._db.execute("UPDATE assistant_gate_requests SET status='confirmed', confirmed_by=? "
                                             "WHERE id=? AND status='staged'", (subject.user, request_id)).rowcount
        if not claimed:
            raise ApiError(409, "state_conflict")
        actor = Actor(subject.user, subject.role, "browser", subject.stepup_at)
        try:
            v = self.studio.submit(kind, name, expected_rev=rev, subject=actor)
        except Refused as e:
            self._release(request_id)
            raise (ApiError(400, "validation_failed", e.issues) if e.code == "invalid" else ApiError(409, "state_conflict")) from None
        except RevConflict as e:
            self._release(request_id)
            raise ApiError(412, "stale_revision", current_rev=e.current_rev) from None
        return {"kind": kind, "name": name, "version": v.version, "state": v.state}

    def _release(self, request_id: str) -> None:
        with self.store._lock:
            self.store._db.execute("UPDATE assistant_gate_requests SET status='staged', confirmed_by=NULL WHERE id=?", (request_id,))


class _Empty:
    body: dict[str, Any] = {}
