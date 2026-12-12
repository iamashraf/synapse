"""Lifecycle routes: create, test, publish, gate, promote to test and to live, roll back, retire, disable,
kill switch, history, approve. One admin may do every step of any change: no second approver (owner ruling 2026-12-08).
Each handler asks the policy once, with the facts it read, before any change and before any 404:
a caller who may not read gets 403, never a hint that a name exists."""
import json
from typing import Annotated

from pydantic import Field, StringConstraints

from synapse.audit.row import SubjectRef
from synapse.flow import simulate
from synapse.flow.loader import FlowFormatError, load_text
from synapse.studio import catalogue, forms, lifecycle
from synapse.studio.api.errors import ApiError
from synapse.studio.api.headers import require_if_match
from synapse.studio.api.page import page_of
from synapse.studio.assistant.staging import diff_bodies
from synapse.studio.audit import StudioUnavailable
from synapse.studio.blocks.common import NAME, VERSION, Strict, version_sha
from synapse.studio.ops import Actor, Refused, _ref
from synapse.studio.policy_rows import A, D
from synapse.studio.store import KINDS, MAX_PAGE, RevConflict, StoreError


class DraftBody(Strict):
    body: dict


class ConfirmBody(Strict):
    confirm: bool  # set by the button; a strict bool, so 1 or "true" is a 422 (Literal[True] lets 1 through)


class RollbackBody(Strict):
    to: str = Field(pattern=f"^{VERSION.pattern}$")


class CanaryBody(Strict):
    share: int = Field(ge=0, le=100)  # percent of real calls; 0 stops the split
    calls: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]] = Field(default_factory=list, max_length=20)  # call ids that always get this version


class ReasonBody(Strict):
    reason_code: str = Field(max_length=40)  # the policy holds the list (reason_code_valid)


class RejectBody(Strict):
    reason_code: str = Field(max_length=40)  # the policy holds the list (reason_code_valid)
    note: str = Field(default="", max_length=200)  # one short line; ops masks it before it is stored


class KillBody(Strict):
    on: bool
    reason_code: str = Field(max_length=40)


def _reply(*a, **kw):
    from synapse.studio.routes import Reply
    return Reply(*a, **kw)


def _target(call) -> tuple[str, str, bool]:
    kind, name = call.path.get("kind", "agent"), call.path["name"]
    return kind, name, kind in KINDS and bool(NAME.fullmatch(name))


def _ver(call) -> str | None:
    v = call.path.get("v", "")
    return v if VERSION.fullmatch(v) else None


def _builtin(kind: str, name: str) -> bool:
    return kind == "tool" and catalogue.get(name) is not None


def _draft_owner(call, d) -> str:
    """As staging.accept: a new draft, or one the caller edited, is the caller's; else its last writer's."""
    return call.subject.user if d is None or call.subject.user in d.editors else d.updated_by


def _actor(call) -> Actor:
    s = call.subject
    return Actor(s.user, s.role, "browser", s.stepup_at)


def _who(call) -> SubjectRef:
    return SubjectRef(identity="studio", listener="internal", audience="control", user=call.subject.user, role=call.subject.role)


def _none() -> ApiError:
    return ApiError(404, "not_found")


def _studio(fn):
    """Run an ops call; map its refusals to the one error shape. Codes are fixed strings, never caller input."""
    try:
        return fn()
    except Refused as e:
        if e.code == "hash":
            raise ApiError(412, "stale_hash") from None
        if e.code == "not_permitted":
            raise ApiError(403, "forbidden") from None
        if e.code == "invalid":
            raise ApiError(400, "validation_failed", e.issues) from None
        raise ApiError(409, "state_conflict", e.issues, refusal=e.code) from None
    except RevConflict as e:
        raise ApiError(412, "stale_revision", current_rev=e.current_rev) from None
    except StoreError as e:
        raise ApiError(*{"not_found": (404, "not_found"), "limit": (413, "too_large"),
                         "invalid": (422, "bad_request")}.get(e.code, (409, "state_conflict"))) from None
    except StudioUnavailable:  # nothing changed: the attempt row is written first
        raise ApiError(503, "studio_unavailable") from None



def _version_view(v, *, body: bool = False) -> dict:
    out = {"kind": v.kind, "name": v.name, "version": v.version, "parent": v.parent, "sha256": v.sha256, "state": v.state,
           "retired_reason": v.retired_reason, "disabled": v.disabled, "regate": v.regate, "created_by": v.created_by,
           "created_at": v.created_at, "editors": list(v.editors), "locks": v.locks}
    return out | ({"body": v.body} if body else {})


def _draft_view(d) -> dict:
    return {"rev": d.rev, "updated_by": d.updated_by, "updated_at": d.updated_at, "editors": list(d.editors),
            "last_validation": d.last_validation}


def _gate_view(g) -> dict:
    return {"version": g.version, "status": g.status, "version_sha": g.version_sha, "report_sha": g.report_sha,
            "report": g.report, "at": g.at}


def _summary(store, kind: str, name: str, staged: list) -> dict:
    d, latest, t, live = (store.get_draft(kind, name), store.latest_version(kind, name), store.test_pointer(kind, name),
                          store.active_version(kind, name))
    if t and (tv := store.get_version(kind, name, t.version)) and tv.state == "retired":
        t = None  # a retired version serves no test call (staged() skips it), so it is not shown as in test
    g = store.get_gate(kind, name, latest.version) if latest else None
    canary = next((r for r in staged if r[:3] == ("canary", kind, name) and r[4]), None)
    body = (live or latest or d).body if (live or latest or d) else None
    title = body.get("title") if isinstance(body, dict) else None
    return {"kind": kind, "name": name, "title": title if isinstance(title, str) else None, "draft_rev": d.rev if d else None,
            "latest": {"version": latest.version, "state": latest.state} if latest else None,
            "test": {"version": t.version, "sha256": t.sha256} if t else None,
            "canary": {"version": canary[3], "share": canary[4]} if canary else None,
            "live": {"version": live.version, "sha256": live.sha256, "disabled": live.disabled, "regate": live.regate}
            if live else None, "gate": g.status if g else None} | (
        {"backend": body.get("backend", "builtin")} if kind == "tool" and isinstance(body, dict) else {}) | _capabilities(body)


def _capabilities(body) -> dict:
    """An MCP tool's capabilities for the list; a body from before them is judged by its write flag and marked assumed."""
    mcp = body.get("mcp") if isinstance(body, dict) else None
    if not isinstance(mcp, dict):
        return {}
    caps = mcp.get("capabilities")
    if isinstance(caps, list):
        return {"capabilities": caps}
    return {"capabilities": ["write", "execute"] if mcp.get("write", True) else ["read"], "capabilities_assumed": True}


def _all_versions(store, kind: str, name: str) -> list:
    out, after = [], None
    while True:
        p = store.list_versions(kind, name, after=after, limit=MAX_PAGE)
        out += p.items
        if p.next is None:
            return out
        after = p.next


def _walk(body: dict, active) -> dict:
    try:
        w = simulate.walk(load_text(json.dumps(body), fmt="json"), active.to_flow_catalogue())
    except (FlowFormatError, ValueError, RecursionError):
        return {"edges": 0, "edges_covered": 0, "issues": ["flow_format"]}
    return {"edges": w.edges, "edges_covered": w.edges_covered, "issues": [i.code for i in w.issues]}


def _issues(issues) -> list[dict]:
    return [{"code": i.code, "path": i.path[:40], "message": i.message[:80]} for i in issues]



def lc_blocks(call):
    call.authorize()
    kind = call.request.query_params.get("kind")  # filtered before paging, so a kind past the first page is still reachable
    if kind is not None and kind not in KINDS:
        raise ApiError(422, "bad_request")
    keys = sorted(f"{k}:{n}" for k, n in call.studio.store.objects() if kind in (None, k))
    staged = call.studio.store.staged()
    return _reply(page_of(keys, call.page(), key=lambda x: x, render=lambda x: _summary(call.studio.store, *x.split(":"), staged)))


def lc_block(call):
    call.authorize()
    kind, name, ok = _target(call)
    store = call.studio.store
    d = store.get_draft(kind, name) if ok else None
    if d is None and (not ok or store.latest_version(kind, name) is None):
        raise _none()
    vs = _all_versions(store, kind, name)

    return _reply(_summary(store, kind, name, store.staged()) | {
        "draft": _draft_view(d) if d else None,
        "versions": page_of(vs, call.page(), key=lambda v: v.version, render=_version_view)})


def lc_draft_get(call):
    call.authorize()
    kind, name, ok = _target(call)
    d = call.studio.store.get_draft(kind, name) if ok else None
    if d is None:
        raise _none()
    return _reply(_draft_view(d) | {"body": d.body}, headers={"ETag": f'"{d.rev}"'})


def lc_form(call):
    call.authorize()
    kind, name, ok = _target(call)
    out = forms.form(kind, name, call.studio.activeset()) if ok else None
    if out is None:
        raise _none()
    return _reply(out)


def lc_versions(call):
    call.authorize()
    kind, name, ok = _target(call)
    vs = _all_versions(call.studio.store, kind, name) if ok else []
    if not vs:
        raise _none()
    return _reply(page_of(vs, call.page(), key=lambda v: v.version, render=_version_view))


def _version_or_404(call):
    kind, name, ok = _target(call)
    v = _ver(call)
    found = call.studio.store.get_version(kind, name, v) if ok and v else None
    if found is None:
        raise _none()
    return found


def lc_version(call):
    call.authorize()
    v = _version_or_404(call)
    # `rollback`: the body of a version that went live and was replaced; the console never holds its release
    return _reply(_version_view(v, body=True) | {"rollback": call.studio._is_rollback(v)})


def lc_gate_get(call):
    call.authorize()
    v = _version_or_404(call)
    g = call.studio.store.get_gate(v.kind, v.name, v.version)
    if g is None:
        raise _none()
    out = _gate_view(g)
    if v.kind == "agent" and g.report.get("red_team_run"):  # which model changed since the last red team run
        out["red_team_stale"] = call.studio.red_team_stale(v.name, v.version)
    return _reply(out)


def lc_diff(call):
    call.authorize()
    kind, name, ok = _target(call)
    q = call.request.query_params
    frm, to = q.get("from", ""), q.get("to", "")
    if not VERSION.fullmatch(frm) or not (to == "draft" or VERSION.fullmatch(to)):
        raise ApiError(422, "bad_request")
    store = call.studio.store
    base = store.get_version(kind, name, frm) if ok else None
    new = (store.get_draft(kind, name) if to == "draft" else store.get_version(kind, name, to)) if ok else None
    if base is None or new is None:
        raise _none()
    risk = lifecycle.risk_of(kind, base.body, new.body)  # from code over the two bodies, never from text
    return _reply({"from": frm, "to": to, "changes": diff_bodies(base.body, new.body)["changes"], "risk": risk,
                   "risk_raising": risk == "R1"})


def lc_history(call):
    call.authorize()
    kind, name, ok = _target(call)
    ts = call.studio.store.transitions(kind, name) if ok else []
    if not ts:
        raise _none()
    return _reply(page_of(ts, call.page(), key=lambda t: f"{t.seq:012d}", render=lambda t: {
        "seq": t.seq, "version": t.version, "op": t.op, "from": t.from_state, "to": t.to_state, "actor": t.actor,
        "reason": t.reason, "at": t.at}))


_MAY_ACTIVATE = frozenset({A, D})  # the roles of rule P56 (studio.activate)


def _note_impact_seen(call, name: str, want: str, vs: list) -> None:
    """Record that this person saw the impact of one version: promoting it to live needs it. Audited like a change."""
    sha = next(v.sha256 for v in vs if v.version == want)

    def seen():
        with call.studio.audit.audited("studio.impact_seen", ref=_ref("agent", name, want), sha=sha, subject=_who(call),
                                       rule_id=call.decision.rule_id):
            call.studio.store.record_impact_seen("agent", name, want, call.subject.user)

    _studio(seen)


def lc_impact(call):
    """Active flows whose locks name this agent. Until the console calls lc_impact_seen, a read of one version by someone who
    may activate still records that they saw it (the old behaviour: a GET that writes)."""
    call.authorize()
    _, name, ok = _target(call)
    store = call.studio.store
    want = call.request.query_params.get("version")
    vs = _all_versions(store, "agent", name) if ok else []
    if not vs or want is not None and want not in {v.version for v in vs}:
        raise _none()
    flows = [{"name": f.name, "version": f.version, "state": f.state} for f in store.all_active()
             if f.kind == "flow" and f"agent:{name}" in (f.locks or {})]
    if want is not None and call.subject.role in _MAY_ACTIVATE:
        _note_impact_seen(call, name, want, vs)
    return _reply({"agent": name, "flows": flows, "versions": [{"version": v.version, "state": v.state} for v in vs]})


def lc_impact_seen(call):
    """The explicit act of having seen one version's impact. Who may do it is a policy row, not a check here."""
    call.authorize()
    _, name, ok = _target(call)
    want = call.request.query_params.get("version")
    vs = _all_versions(call.studio.store, "agent", name) if ok else []
    if want is None or want not in {v.version for v in vs}:
        raise _none()
    _note_impact_seen(call, name, want, vs)
    return _reply({"agent": name, "version": want, "seen": True})


def lc_kill_get(call):
    call.authorize()
    store = call.studio.store
    return _reply({"on": store.meta_get("kill_switch") == "1", "reason_code": store.meta_get("kill_switch_reason")})



def lc_draft_put(call):
    kind, name, ok = _target(call)
    store = call.studio.store
    d = store.get_draft(kind, name) if ok else None
    call.authorize({"created_by": _draft_owner(call, d), "origin": "builtin" if _builtin(kind, name) else "admin"})
    if not ok:
        raise _none()
    body = call.body.body
    if "name" in body and body["name"] != name:
        raise ApiError(422, "bad_request")
    h = call.request.headers
    if d is None:
        if h.get("if-none-match", "").strip() != "*":
            raise ApiError(412, "stale_revision", current_rev=0) if "if-match" in h else ApiError(428, "precondition_required")
    elif h.get("if-none-match", "").strip() == "*":
        raise ApiError(412, "stale_revision", current_rev=d.rev)
    else:
        rev = int(require_if_match(call.request, kind="rev"))
        if rev != d.rev:
            raise ApiError(412, "stale_revision", current_rev=d.rev)
    def save():
        rule = call.decision.rule_id
        with call.studio.audit.audited("studio.draft_save", ref=_ref(kind, name, None), sha=version_sha(body), subject=_who(call),
                                       rule_id=rule) as out:
            try:
                saved = (store.create_draft(kind, name, body, actor=call.subject.user, reopen=True) if d is None
                         else store.put_draft(kind, name, body, expected_rev=d.rev, actor=call.subject.user))
            except RevConflict:
                out.refused(rule, "stale revision")
                raise
            out.ok("created" if d is None else "updated")
            return saved

    try:
        saved = _studio(save)
    except ApiError as e:
        if e.code == "state_conflict" and (cur := store.get_draft(kind, name) or d) is not None:  # "exists": a create raced another
            raise ApiError(412, "stale_revision", current_rev=cur.rev) from None
        raise
    return _reply({"kind": kind, "name": name, "rev": saved.rev}, 201 if d is None else 200, headers={"ETag": f'"{saved.rev}"'})


def lc_draft_delete(call):
    kind, name, ok = _target(call)
    d = call.studio.store.get_draft(kind, name) if ok else None
    call.authorize({"created_by": _draft_owner(call, d), "origin": "builtin" if _builtin(kind, name) else "admin"})
    if d is None:
        raise _none()
    rev = int(require_if_match(call.request, kind="rev"))
    _studio(lambda: call.studio.discard_draft(kind, name, expected_rev=rev, subject=_actor(call)))
    return _reply({"kind": kind, "name": name, "discarded": True})


def lc_draft_test(call):
    kind, name, ok = _target(call)
    store, studio = call.studio.store, call.studio
    d = store.get_draft(kind, name) if ok else None
    call.authorize({"created_by": _draft_owner(call, d), "origin": "builtin" if _builtin(kind, name) else "admin"})
    if d is None:
        raise _none()
    active = studio.activeset()
    issues = studio.check(kind, name, d.body, active)
    if issues is None:
        raise ApiError(409, "state_conflict", refusal="invalid")  # fail closed: no validator
    _studio(lambda: store.set_validation(kind, name, d.rev, {"ok": not issues, "issues": [
        {"code": i.code, "path": i.path, "message": i.message} for i in issues]}))
    out = {"ok": not issues, "issues": _issues(issues), "rev": d.rev}
    if kind == "flow" and not issues:
        out["walk"] = _walk(d.body, active)
    return _reply(out)


def lc_publish(call):
    kind, name, ok = _target(call)
    d = call.studio.store.get_draft(kind, name) if ok else None
    call.authorize({"created_by": _draft_owner(call, d)})
    if d is None:
        raise _none()
    rev = int(require_if_match(call.request, kind="rev"))
    return call.once(lambda: _reply(_version_view(_studio(
        lambda: call.studio.submit(kind, name, expected_rev=rev, subject=_actor(call)))), 201))



def _version_call(call, attrs=None):
    """The version, after the policy has seen its creator; 404 when there is none."""
    kind, name, ok = _target(call)
    v = _ver(call)
    found = call.studio.store.get_version(kind, name, v) if ok and v else None
    call.authorize({"created_by": found.created_by if found else None, **(attrs or {})})
    if found is None:
        raise _none()
    return found


def lc_gate_run(call):
    v = _version_call(call)
    if call.body.confirm is not True:
        raise ApiError(422, "bad_request")
    g = _studio(lambda: call.studio.run_gate(v.kind, v.name, v.version, subject=_actor(call)))
    return _reply(_gate_view(g))


def lc_promote_test(call):
    v = _version_call(call)
    sha = require_if_match(call.request, kind="sha")
    out = _studio(lambda: call.studio.promote_test(v.kind, v.name, v.version, sha=sha, subject=_actor(call)))
    t = call.studio.store.test_pointer(v.kind, v.name)
    return _reply(_version_view(out) | {"test": {"version": t.version, "sha256": t.sha256}})


def lc_promote_live(call):
    v = _version_call(call)
    sha = require_if_match(call.request, kind="sha")
    return call.once(lambda: _reply(_version_view(_studio(
        lambda: call.studio.activate(v.kind, v.name, v.version, sha=sha, subject=_actor(call))))))


def lc_promote_canary(call):
    v = _version_call(call)
    sha = require_if_match(call.request, kind="sha")
    return _reply(_version_view(_studio(lambda: call.studio.promote_canary(
        v.kind, v.name, v.version, sha=sha, share=call.body.share, calls=call.body.calls, subject=_actor(call)))))


def lc_approve(call):
    """An optional record that this person reviewed one candidate, bound to its sha (If-Match) and its gate report; needs a step-up."""
    v = _version_call(call)
    if require_if_match(call.request, kind="sha") != v.sha256:
        raise ApiError(412, "stale_hash")
    _studio(lambda: call.studio.approve(v.kind, v.name, v.version, subject=_actor(call)))
    return _reply(_version_view(v))


def lc_reject(call):
    """An admin, designer or supervisor turns a candidate down, bound to its sha (If-Match) like approve; needs a step-up."""
    v = _version_call(call, {"reason_code": call.body.reason_code})
    if require_if_match(call.request, kind="sha") != v.sha256:
        raise ApiError(412, "stale_hash")
    out = _studio(lambda: call.studio.reject(v.kind, v.name, v.version, reason_code=call.body.reason_code,
                                             note=call.body.note, subject=_actor(call)))
    return _reply(_version_view(out))


def lc_retire(call):
    v = _version_call(call, {"reason_code": call.body.reason_code})
    sha = require_if_match(call.request, kind="sha")
    return _reply(_version_view(_studio(lambda: call.studio.retire(
        v.kind, v.name, v.version, sha=sha, reason_code=call.body.reason_code, subject=_actor(call)))))


def lc_disable(call):
    v = _version_call(call, {"reason_code": call.body.reason_code})
    sha = require_if_match(call.request, kind="sha")
    return _reply(_version_view(_studio(lambda: call.studio.disable(
        v.kind, v.name, v.version, sha=sha, reason_code=call.body.reason_code, subject=_actor(call)))))


def lc_rollback(call):
    call.authorize()
    kind, name, ok = _target(call)
    old = call.studio.store.get_version(kind, name, call.body.to) if ok else None
    if old is None:
        raise _none()
    return call.once(lambda: _reply(_version_view(_studio(
        lambda: call.studio.rollback_candidate(kind, name, old.version, subject=_actor(call)))), 201))


def flow_catalogue(call):
    """What a studio flow may name right now: the active set's tools, agents and lines, as plain lists (the console builds the palette),
    and the active flows a call step may name."""
    call.authorize()
    c = call.studio.activeset().to_flow_catalogue()
    return _reply({"tools": [{"name": t.name, "agents": sorted(t.agents), "call_actions": sorted(t.call_actions), "searches": t.searches,
                              "writes": t.writes}
                             for t in sorted(c.tools, key=lambda t: t.name)],
                   "line_ids": sorted(c.line_ids), "runnable_actions": sorted(c.runnable_actions), "agents": sorted(c.agents),
                   # the active flows' bodies: the console checks a call step's target and carried keys against them
                   "flows": {v.name: v.body for v in call.studio.store.all_active() if v.kind == "flow"}})


def lc_kill_put(call):
    b = call.body
    call.authorize({"on": b.on, "reason_code": b.reason_code})
    _studio(lambda: call.studio.kill_switch(b.on, reason_code=b.reason_code, subject=_actor(call)))
    return _reply({"on": b.on, "reason_code": b.reason_code})


HANDLERS = {f.__name__: f for f in (
    lc_blocks, lc_block, lc_form, lc_draft_get, lc_draft_put, lc_draft_delete, lc_draft_test, lc_publish, lc_versions, lc_version, lc_diff,
    lc_gate_run, lc_gate_get, lc_promote_test, lc_promote_canary, lc_promote_live, lc_approve, lc_reject, lc_rollback, lc_retire, lc_disable, lc_impact, lc_impact_seen,
    lc_history, lc_kill_get, lc_kill_put, flow_catalogue)}
