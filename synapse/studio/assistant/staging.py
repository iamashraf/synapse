"""Proposals: the assistant stages a full body and a diff; only an admin's accept writes a draft, through the same
validators and the same revision check a human save uses. A gate request is staged; only the admin's confirm runs it.
Risk comes from lifecycle.risk_of over the bodies, never from anything the assistant says."""
import json
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from synapse.audit.row import SubjectRef
from synapse.flow import simulate
from synapse.flow.loader import FlowFormatError, load_text
from synapse.policy.model import Subject
from synapse.studio import lifecycle
from synapse.studio.api.errors import ApiError
from synapse.studio.activeset import ActiveSet
from synapse.studio.assistant.overlay import _KINDS, draft_names, overlay_activeset
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.tools import ToolContext, current_role, effective_allowed
from synapse.studio.blocks.common import BlockIssue, canonical_json, version_sha
from synapse.studio.blocks.tool import builtin_tooldefs
from synapse.studio.audit import StudioUnavailable
from synapse.studio.ops import Actor, Refused, Studio, _ref
from synapse.studio.store import MAX_BODY_BYTES, Draft, RevConflict, StoreError

MAX_FIX_ROUNDS = 3
PROPOSAL_TTL = timedelta(hours=4)
GATEWAY = "staff-gateway"
Status = Literal["staged", "accepted", "rejected", "invalid"]


def _walk(base: dict, new: dict, prefix: list[str], out: list[dict]) -> None:
    for k in sorted(base.keys() | new.keys()):
        path = [*prefix, k]  # a list, so a key that holds a dot is one key
        if k not in base:
            out.append({"path": path, "op": "add", "before": None, "after": new[k]})
        elif k not in new:
            out.append({"path": path, "op": "remove", "before": base[k], "after": None})
        elif isinstance(base[k], dict) and isinstance(new[k], dict):
            _walk(base[k], new[k], path, out)
        elif base[k] != new[k]:
            out.append({"path": path, "op": "replace", "before": base[k], "after": new[k]})


def diff_bodies(base: dict, new: dict) -> dict:
    """The structural difference of two bodies: one change per differing key, nested dicts walked, lists and scalars whole.
    A path is a list of keys. Ids are c0, c1, ... in path order, so the same two bodies always give the same ids.
    Pure code: nothing a model says."""
    changes: list[dict] = []
    _walk(base, new, [], changes)
    return {"changes": [{"id": f"c{i}", **c} for i, c in enumerate(changes)]}


def apply_changes(base: dict, changes: Sequence[dict], change_ids: Sequence[str]) -> dict:
    """A copy of base with only the chosen changes applied. ValueError for none, a repeated id or an unknown id."""
    known = {c["id"]: c for c in changes}
    if not change_ids or len(set(change_ids)) != len(change_ids) or set(change_ids) - known.keys():
        raise ValueError("change ids")
    out = json.loads(json.dumps(base))
    for cid in change_ids:
        c = known[cid]
        if not c["path"]:
            raise ValueError("path")
        *parents, leaf = c["path"]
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
    diff: dict
    risk: str
    status: Status
    issues: tuple[BlockIssue, ...]
    draft_deps: tuple[tuple[str, str], ...] = ()

    @property
    def risk_raising(self) -> bool:
        return self.risk == "R1"

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "base_rev": self.base_rev, "diff": self.diff,
                "risk": self.risk, "risk_raising": self.risk_raising, "status": self.status,
                "issues": [{"code": i.code, "path": i.path[:40], "message": i.message[:80]} for i in self.issues],
                "draft_deps": [{"kind": k, "name": n} for k, n in self.draft_deps]}


def _deps_in(kind: str, body: dict, drafts: frozenset[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """What the body refers to that exists only as a draft of this chat, read from the body and never from chat text.
    A body of the wrong shape (it is staged as invalid) refers to nothing."""
    if kind == "agent":
        grants, policies, guardrail = body.get("grants", []), body.get("policies", []), body.get("guardrail")
        if not all(isinstance(v, list) and all(isinstance(n, str) for n in v) for v in (grants, policies)):
            return ()
        refs = [("tool", n) for n in grants] + [("policy", n) for n in policies]
        if isinstance(guardrail, str) and guardrail:
            refs.append(("guardrail", guardrail))
        elif guardrail is not None:
            return ()
    elif kind == "flow":
        steps = body.get("steps", {})
        if not isinstance(steps, dict) or not all(isinstance(s, dict) for s in steps.values()):
            return ()
        names = [s["agent"] for s in steps.values() if "agent" in s]
        if not all(isinstance(n, str) for n in names):
            return ()
        refs = [("agent", n) for n in names]
    else:
        return ()
    return tuple(dict.fromkeys(r for r in refs if r in drafts))


def _issues_json(issues) -> str:
    return json.dumps([[i.code, i.path, i.message] for i in issues])


class Staging:
    def __init__(self, studio: Studio, assistant: AssistantStore, chain, *, roles: Callable[[str], str | None],
                 checks: Mapping[str, Callable] | None = None):
        """`roles` gives a user's role now (the staff directory); None when the user is no longer staff. `checks` replaces the
        studio's submit validator for a kind whose draft check differs (a flow: the draft check, without the engine rule)."""
        self.studio, self.assistant, self.chain, self.roles = studio, assistant, chain, roles
        self.checks = checks or {}
        self.store = studio.store


    def _base(self, kind: str, name: str, base_rev: int | None) -> tuple[dict, str]:
        """The body a proposal is measured against, and its sha: the draft at base_rev, else the active version, else empty."""
        if base_rev is not None:
            d = self.store.get_draft(kind, name)
            if d is None:
                raise StoreError("not_found", "draft")
            if d.rev != base_rev:
                raise ApiError(412, "stale_revision", current_rev=d.rev)
            return d.body, version_sha(d.body)
        if self.store.get_draft(kind, name) is not None:  # accept would create a draft that exists: a proposal that can never be saved
            raise StoreError("exists", "draft: pass its draft_rev as base_rev")
        v = self.store.active_version(kind, name)
        return (v.body, v.sha256) if v else ({}, "none")

    def session_activeset(self, sid: str) -> ActiveSet:
        """The live set plus the current bodies of the drafts this session has accepted; a deleted draft is skipped."""
        with self.store._lock:
            rows = self.store._db.execute(
                "SELECT DISTINCT p.kind, p.name, s.user FROM assistant_proposals p JOIN assistant_sessions s ON s.id=p.session "
                f"WHERE p.session=? AND p.status='accepted' AND p.kind IN ({','.join('?' * len(_KINDS))})",
                (sid, *_KINDS)).fetchall()
        # only a draft the session's admin edits: a same-named draft another admin recreated is not theirs
        drafts = {(k, n): d.body for k, n, u in rows if (d := self.store.get_draft(k, n)) is not None and u in d.editors}
        return overlay_activeset(self.studio.activeset(), drafts)

    def _validate(self, kind: str, name: str, body: dict, sid: str, active: ActiveSet | None = None) -> list[BlockIssue]:
        active = self.session_activeset(sid) if active is None else active
        if check := self.checks.get(kind):
            return check(body, active)
        issues = self.studio.check(kind, name, body, active)
        return [BlockIssue("no_validator", "", "no validator for this kind")] if issues is None else issues  # fail closed

    def propose(self, ctx: ToolContext, kind: str, name: str, base_rev: int | None, body: dict) -> Proposal:
        if kind == "tool" and name in builtin_tooldefs():
            raise StoreError("invalid", "built-in")
        if len(canonical_json(body)) > MAX_BODY_BYTES:
            raise StoreError("limit", "body over 64 KiB")
        base, base_sha = self._base(kind, name, base_rev)
        overlay = self.session_activeset(ctx.session.id)  # built once: validate, walk and deps read the same set
        issues = self._validate(kind, name, body, ctx.session.id, overlay)
        diff = diff_bodies(base, body)
        if not diff["changes"]:
            raise StoreError("invalid", "no_change")
        if kind == "flow" and not issues:
            diff["walk"] = self._walk(body, ctx.session.id, overlay)
        active = self.store.active_version(kind, name)
        risk = lifecycle.risk_of(kind, active.body if active else None, body)
        status: Status = "invalid" if issues else "staged"
        pid = "p" + secrets.token_hex(8)
        now = self.store._clock()

        def insert() -> None:  # the fix-round count and the insert are one transaction: concurrent calls cannot both pass
            db = self.store._db
            rounds = db.execute("SELECT count(*) FROM assistant_proposals WHERE session=? AND kind=? AND name=? "
                                "AND status='invalid'", (ctx.session.id, kind, name)).fetchone()[0]
            if rounds >= MAX_FIX_ROUNDS:
                raise StoreError("limit", "fix rounds")
            db.execute("INSERT INTO assistant_proposals (id, session, kind, name, base_rev, body, diff, risk, status, issues, "
                       "created_at, base_sha, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (pid, ctx.session.id, kind, name, base_rev, canonical_json(body).decode(), canonical_json(diff).decode(),
                        risk, status, _issues_json(issues), now.isoformat(), base_sha, (now + PROPOSAL_TTL).isoformat()))

        self.store.transaction(insert)
        return Proposal(pid, ctx.session.id, kind, name, base_rev, diff, risk, status, tuple(issues),
                        _deps_in(kind, body, draft_names(overlay)))

    def _walk(self, body: dict, sid: str, active: ActiveSet | None = None) -> dict:
        try:
            doc = load_text(json.dumps(body), fmt="json")
        except FlowFormatError:
            return {"edges": 0, "edges_covered": 0, "issues": ["flow_format"]}
        w = simulate.walk(doc, (self.session_activeset(sid) if active is None else active).to_flow_catalogue())
        return {"edges": w.edges, "edges_covered": w.edges_covered, "issues": [i.code for i in w.issues]}

    def stage_gate_request(self, ctx: ToolContext, kind: str, name: str) -> dict:
        """Stages "submit this draft as a candidate" at its current revision and content. Nothing runs."""
        d = self.store.get_draft(kind, name)
        if d is None:
            raise StoreError("not_found", "draft")
        rid, sha = "r" + secrets.token_hex(8), version_sha(d.body)
        with self.store._lock:
            now = self.store._clock()
            self.store._db.execute("INSERT INTO assistant_gate_requests (id, session, kind, name, rev, draft_sha, status, "
                                   "created_at, expires_at) VALUES (?,?,?,?,?,?,'staged',?,?)",
                                   (rid, ctx.session.id, kind, name, d.rev, sha, now.isoformat(), (now + PROPOSAL_TTL).isoformat()))
        return {"id": rid, "status": "staged", "rev": d.rev, "draft_sha": sha}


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

    def _current(self, subject: Subject) -> Subject:
        """The admin with the role the staff directory gives now; a demoted or removed admin is refused."""
        role = current_role(self.roles, subject.user)
        if role is None:
            raise ApiError(403, "forbidden")
        return replace(subject, role=role)

    def _live(self, sid: str, expires_at: str) -> None:
        """An accept or a confirm needs an open session and an unexpired row."""
        sess = self.assistant.session(sid)
        if sess is None or sess.status != "open":
            raise ApiError(409, "state_conflict")
        try:
            expired = datetime.fromisoformat(expires_at) <= self.store._clock()
        except ValueError:  # an empty or unreadable expiry counts as expired
            expired = True
        if expired:
            raise ApiError(410, "proposal_expired")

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
                "SELECT t.id, t.kind, t.name, t.base_rev, t.diff, t.risk, t.status, t.issues, t.body FROM assistant_proposals t "
                "JOIN assistant_sessions s ON s.id=t.session WHERE t.session=? AND s.user=? AND (? IS NULL OR t.id=?) "
                "ORDER BY t.created_at, t.id", (sid, subject.user, pid, pid)).fetchall()
        drafts = draft_names(self.session_activeset(sid)) if rows else frozenset()
        return [{"id": r[0], "kind": r[1], "name": r[2], "base_rev": r[3], "diff": json.loads(r[4]), "risk": r[5],
                 "risk_raising": r[5] == "R1", "class": r[5], "status": r[6],
                 "issues": [{"code": c, "path": p[:40], "message": m[:80]} for c, p, m in json.loads(r[7])],
                 "draft_deps": [{"kind": k, "name": n} for k, n in _deps_in(r[1], json.loads(r[8]), drafts)]} for r in rows]

    def accept(self, subject: Subject, proposal_id: str, change_ids: list[str], *, if_match_rev: int) -> Draft:
        self._admin_only(subject)
        subject = self._current(subject)
        kind, name, base_rev, base_sha, diff_text, status, sid, expires = self._row(
            "assistant_proposals", "t.kind, t.name, t.base_rev, t.base_sha, t.diff, t.status, t.session, t.expires_at",
            proposal_id, subject)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        self._live(sid, expires)
        diff = json.loads(diff_text)
        d = self.store.get_draft(kind, name)
        owner = subject.user if d is None or subject.user in d.editors else d.updated_by
        if not effective_allowed(subject, "draft.propose", {"created_by": owner}, now=self.studio.clock()):
            raise ApiError(403, "forbidden")
        active = self.store.active_version(kind, name)
        if base_rev is not None:
            if d is None or d.rev != base_rev or if_match_rev != base_rev:
                raise ApiError(412, "stale_revision", current_rev=d.rev if d else 0)
            base, current = d.body, version_sha(d.body)
        else:  # a new draft from the active version: it must still be the version the admin was shown
            base, current = (active.body, active.sha256) if active else ({}, "none")
        if current != base_sha:
            raise ApiError(409, "stale_hash")
        try:
            body = apply_changes(base, diff["changes"], change_ids)
        except ValueError:
            raise ApiError(400, "bad_request") from None
        issues = self._validate(kind, name, body, sid)
        if issues:
            raise ApiError(400, "validation_failed", tuple(issues))
        risk = lifecycle.risk_of(kind, active.body if active else None, body)  # of the body actually applied, a subset or not

        def write() -> Draft:
            if self.store._db.execute("SELECT status FROM assistant_sessions WHERE id=?", (sid,)).fetchone()[0] != "open":
                raise ApiError(409, "state_conflict")  # the session ended after the early checks
            if not self.store._db.execute("UPDATE assistant_proposals SET status='accepted', risk=? WHERE id=? AND status='staged'",
                                          (risk, proposal_id)).rowcount:
                raise ApiError(409, "state_conflict")  # a second accept got there first; claimed before any write
            if base_rev is None:
                saved = self.store.create_draft(kind, name, body, actor=subject.user)
            else:
                saved = self.store.put_draft(kind, name, body, expected_rev=base_rev, actor=subject.user)
            return saved

        who = SubjectRef(identity="studio", listener="internal", audience="control", user=subject.user, role=subject.role)
        ref, audit = _ref(kind, name, None), self.studio.audit
        try:  # attempt rows first, outcome rows after, as ops does: no attempt row, no change
            with audit.audited("studio.assistant_accept", ref=ref, sha=version_sha(diff), subject=who, rule_id="P61"):
                with audit.audited("studio.draft_save", ref=ref, sha=version_sha(body), subject=who, rule_id="P51") as out:
                    try:
                        saved = self.store.transaction(write)
                    except RevConflict:
                        out.refused("P51", "stale revision")
                        raise
                    out.ok("created" if base_rev is None else "updated")
        except RevConflict as e:
            raise ApiError(412, "stale_revision", current_rev=e.current_rev) from None
        except StoreError as e:
            if e.code == "exists":
                raise ApiError(409, "state_conflict") from None
            raise
        except StudioUnavailable:
            raise ApiError(503, "studio_unavailable") from None
        return saved

    def reject(self, subject: Subject, proposal_id: str) -> None:
        self._admin_only(subject)
        (status,) = self._row("assistant_proposals", "t.status", proposal_id, subject)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        with self.store._lock:
            n = self.store._db.execute("UPDATE assistant_proposals SET status='rejected' WHERE id=? AND status='staged'",
                                       (proposal_id,)).rowcount
        if n == 0:  # an accept committed since the read: its status stands
            raise ApiError(409, "state_conflict")

    def confirm_gate_request(self, subject: Subject, request_id: str) -> dict:
        """The admin's confirm click: submits the staged draft through ops.submit as the admin (never the assistant).
        The gate run, the approvals and the activation stay with the runner and staff."""
        self._admin_only(subject)
        subject = self._current(subject)
        kind, name, rev, sha, status, sid, expires = self._row(
            "assistant_gate_requests", "t.kind, t.name, t.rev, t.draft_sha, t.status, t.session, t.expires_at", request_id, subject)
        if status != "staged":
            raise ApiError(409, "state_conflict")
        self._live(sid, expires)
        d = self.store.get_draft(kind, name)
        if d is None or d.rev != rev or version_sha(d.body) != sha:
            raise ApiError(409, "stale_hash")
        owner = subject.user if subject.user in d.editors else d.updated_by
        if not effective_allowed(subject, "gate.request", {"created_by": owner}, now=self.studio.clock()):
            raise ApiError(403, "forbidden")
        with self.store._lock:  # claim the request first, so a second click cannot submit again
            claimed = self.store._db.execute("UPDATE assistant_gate_requests SET status='confirmed', confirmed_by=? "
                                             "WHERE id=? AND status='staged' AND session IN "
                                             "(SELECT id FROM assistant_sessions WHERE status='open')",
                                             (subject.user, request_id)).rowcount
        if not claimed:
            raise ApiError(409, "state_conflict")
        actor = Actor(subject.user, subject.role, "browser", subject.stepup_at)
        try:
            v = self.studio.submit(kind, name, expected_rev=rev, subject=actor)
        except BaseException as e:  # whatever stopped the submit, the request goes back to staged
            self._release(request_id)
            if isinstance(e, Refused):
                raise (ApiError(400, "validation_failed", e.issues) if e.code == "invalid" else ApiError(409, "state_conflict")) from None
            if isinstance(e, RevConflict):
                raise ApiError(412, "stale_revision", current_rev=e.current_rev) from None
            if isinstance(e, StudioUnavailable):
                raise ApiError(503, "studio_unavailable") from None
            raise
        return {"kind": kind, "name": name, "version": v.version, "state": v.state}

    def _release(self, request_id: str) -> None:
        with self.store._lock:
            self.store._db.execute("UPDATE assistant_gate_requests SET status='staged', confirmed_by=NULL WHERE id=?", (request_id,))

