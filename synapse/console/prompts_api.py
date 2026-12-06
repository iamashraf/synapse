"""Prompts screen: the registry's versions per agent with state, lineage, gate and evidence; staff feedback; and the
person-gated release: promote a candidate, roll back to the previous live version.

Reads: supervisor and admin (prompts.read). Feedback: supervisor and admin (prompts.feedback). Release: supervisor and admin (prompts.release).
A release spends a fresh password grant for that exact request (stepup.py; If-Match is the version file's sha256, so the
grant binds the bytes). The gate is never a client claim: promote re-runs the registry's own check on the stored gate report
(states.promote_problem, then change_state re-checks from disk). A version whose class is R1 in prompt_risk.json (all R0 since the 2026-11-29 ruling: nobody needs a second person) also needs a second admin who did not request it (studio/approval.py, mode second_person).
Rollback re-activates the previous live version with a fresh password and no second person.

Delivery is not changed here: agents load prompts/ from the app image, so a release is "pending rollout" until the image is
rebuilt and the agents restarted. The running version comes from call-state's copy of the same image (/staff/prompts/usage).
Release rows (who, from/to, masked reason, gate hash, approval ids) live in console.sqlite3; the audit row carries codes only;
the registry transition names the staff id. No prompt text is logged: the diff route returns it to the page as plain text."""
import asyncio
import difflib
import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from synapse.prompts.registry import VersionEntry, check_names, gated_models, load_registry, raw_sha256, read_raw
from synapse.prompts.states import change_state, promote_problem, rollback, status
from synapse.studio.approval import ApprovalRow, required_signers, satisfied

from . import stepup
from .auth import Subject, audit, audit_off, require
from .callstate_client import CallStateDown
from .calls_api import CALL_ID, CallsConfig
from .errors import ApiError
from .masking import mask_capped
from .store import tx
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
CODES = ("wrong_answer", "missed_verification", "unclear_wording", "too_long", "tone", "policy_breach",
         "unneeded_handoff", "missed_handoff", "wrong_refusal", "good_example", "other")
NOTE_MAX = REASON_MAX = 200
DIFF_MAX = 2000  # lines; a longer diff is cut and says so
USAGE_TIMEOUT = 3.0
_WRITE = threading.Lock()  # one console writer of registry.json at a time. shortcut: a host CLI run at the same moment can still race (states._save)
ETAG = re.compile(r'"?([0-9a-f]{64})"?')


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: Literal[CODES]  # type: ignore[valid-type]
    note: str = Field("", max_length=1000)  # masked and cut to NOTE_MAX
    improve: bool = False
    call_id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    score: int | None = Field(None, ge=1, le=5)


class PromoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=3, max_length=1000)


class RollbackBody(PromoteBody):
    outcome: Literal["retired", "rejected"] = "retired"


def one_line(text: str, cap: int) -> str:
    return mask_capped(" ".join(text.split()))[:cap]


RISK_TABLE_PATH = Path(__file__).with_name("prompt_risk.json")


def risk_of_class(cls: str) -> str:
    """R0 or R1 for a class in prompt_risk.json, read on each call so an edit applies without a restart. A missing key,
    a bad value or an unreadable file counts as R1: a broken table never loosens the rule."""
    try:
        v = json.loads(RISK_TABLE_PATH.read_text()).get(cls)
    except (OSError, ValueError, AttributeError):
        return "R1"
    return v if v in ("R0", "R1") else "R1"


def first_release(entry) -> bool:
    """A brand-new agent: no version of it has ever been live."""
    return not any(x.state in ("active", "retired") for x in entry.versions.values())


def safety_critical(agent: str, v: VersionEntry, first: bool = False) -> bool:
    """Needs a second admin when any class that applies to this version is R1 in the table. Classes: a recorded frozen-block
    change; an observer prompt (signal-only: a workflow designer reviews its feedback); a caller-facing guard or citation
    prompt (the optimizer's denylist minus the observers); the first release of a brand-new agent."""
    from synapse.control.observers import OBSERVERS
    from synapse.evals.gepa import denied  # lazy: the optimizer module is only needed for its name rule
    classes = ["frozen_change"] if v.frozen_change else []
    if agent in OBSERVERS:
        classes.append("observer")
    elif denied(agent):
        classes.append("guard_or_citation")
    if first:
        classes.append("new_agent")
    return any(risk_of_class(c) == "R1" for c in classes)


def gate_sha(gate: dict | None) -> str | None:
    return None if not gate else hashlib.sha256(json.dumps(gate, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def writable(root: Path) -> bool:
    return os.access(root, os.W_OK) and os.access(root / "registry.json", os.W_OK)


def _created(entry, version: str, v: VersionEntry) -> str:
    return next((t.at for t in entry.transitions if t.version == version and t.from_state is None), v.state_changed_at)


def _staff(u) -> str:
    return u.staff_id or str(u.id)


def build_router(root: Path, calls: CallsConfig, db: Path, clock) -> APIRouter:
    r = APIRouter(prefix="/api")
    client = calls.client
    releaser = require("prompts.release", own=(RateLimit(clock, limit=10), "Too many release attempts. Try again in a minute."))

    def registry(agent: str | None = None):
        """The whole file's structure is validated; no agent's active hash check runs (the screen reports `health`
        instead, and change_state runs every check before it writes)."""
        try:
            if agent is not None:
                check_names(agent)
            reg = load_registry(root, "")  # "": an agent name that cannot exist, so no active-hash check runs
        except ValueError:
            if agent is not None:
                raise ApiError(404, "not_found", "No such prompt agent.") from None
            raise ApiError(503, "registry_unreadable", "The prompt registry cannot be read.") from None
        if agent is not None and agent not in reg.agents:
            raise ApiError(404, "not_found", "No such prompt agent.")
        return reg

    async def usage(call_id: str | None = None) -> tuple[dict, str]:
        if client is None:
            return {"running": {}, "items": []}, "off"
        try:
            got = await asyncio.wait_for(client.prompt_usage(call_id), USAGE_TIMEOUT)
            if not isinstance(got, dict) or not isinstance(got.get("items"), list) or not isinstance(got.get("running"), dict):
                raise TypeError("shape")
        except (CallStateDown, TimeoutError, TypeError) as e:
            log.warning(json.dumps({"event": "prompt_usage_unavailable", "error_type": type(e).__name__}))
            return {"running": {}, "items": []}, "unavailable"
        return got, "ok"

    def running_of(u: dict, agent: str) -> str | None:
        v = u["running"].get(agent)
        return v if isinstance(v, str) and re.fullmatch(r"v[0-9]{3}", v) else None

    @r.get("/prompts")
    async def agents(_: Subject = Depends(require("prompts.read"))):
        """Every registry agent: the registry's active version, the version the running image serves, and what is waiting."""
        reg, (u, status) = await asyncio.to_thread(registry), await usage()
        out = []
        for agent, e in sorted(reg.agents.items()):
            active = next((k for k, v in e.versions.items() if v.state == "active"), None)
            run = running_of(u, agent)
            out.append({"agent": agent, "active": active, "running": run,
                        "pending_rollout": None if run is None or active is None else run != active,
                        "candidates": sum(v.state == "candidate" for v in e.versions.values()),
                        "safety_critical": any(safety_critical(agent, v, first_release(e)) for v in e.versions.values())})
        return {"agents": out, "evidence": status, "writable": writable(root)}

    def feedback_rows(agent: str) -> list[dict]:
        with tx(db) as c:
            rows = c.execute("SELECT id, version, call_id, code, note, score, improve, author, author_role, at FROM review_feedback "
                             "WHERE actor_type='ai_agent' AND actor_id=? ORDER BY at DESC, id DESC LIMIT 200", (agent,)).fetchall()
        return [{"id": i, "version": v, "call_id": cid, "code": code, "note": note, "score": s, "improve": bool(imp),
                 "author": a, "author_role": ar, "at": at} for i, v, cid, code, note, s, imp, a, ar, at in rows]

    def releases(agent: str) -> list[dict]:
        with tx(db) as c:
            rows = c.execute("SELECT id, action, from_version, to_version, actor, role, reason, gate_sha, approvals, at FROM prompt_releases "
                             "WHERE agent=? ORDER BY id DESC LIMIT 100", (agent,)).fetchall()
        return [{"id": i, "action": a, "from_version": f, "to_version": t, "actor": who, "role": role, "reason": why,
                 "gate_sha": g, "approvals": json.loads(ap), "at": at} for i, a, f, t, who, role, why, g, ap, at in rows]

    def approval_rows(agent: str, version: str) -> list[tuple]:
        with tx(db) as c:
            return c.execute("SELECT id, kind, version_sha, gate_sha, approver, at, stepup_at FROM prompt_approvals "
                             "WHERE agent=? AND version=? ORDER BY id", (agent, version)).fetchall()

    def scorecards(call_ids: list[str]) -> dict:
        tally, scored = {"yes": 0, "partly": 0, "no": 0}, 0
        ids = [c for c in call_ids if isinstance(c, str) and CALL_ID.fullmatch(c)][:200]
        if ids:
            with tx(db) as c:
                rows = c.execute(f"SELECT scorecard FROM review_scores WHERE call_id IN ({','.join('?' * len(ids))})", ids).fetchall()
            for (card,) in rows:
                scored += 1
                for item in json.loads(card):
                    if item.get("score") in tally:
                        tally[item["score"]] += 1
        return {"scored_calls": scored, "items": tally}

    def approval_view(agent: str, version: str, v: VersionEntry, who: Subject, first: bool) -> dict | None:
        if v.state != "candidate" or not safety_critical(agent, v, first):
            return None
        sha, g = raw_sha256(agent, version, root), gate_sha(v.gate)
        rows = [x for x in approval_rows(agent, version) if (x[2], x[3]) == (sha, g)]
        return {"needed": True, "requested_by": sorted({x[4] for x in rows if x[1] == "request"}),
                "mine": _staff(who.user) in {x[4] for x in rows if x[1] == "request"}}

    def detail_sync(agent: str, u: dict, who: Subject) -> dict:
        reg = registry(agent)
        e = reg.agents[agent]
        active = next((k for k, v in e.versions.items() if v.state == "active"), None)
        per = {i.get("version"): i for i in u["items"] if isinstance(i, dict) and i.get("agent") == agent}
        rel = releases(agent)
        fb = feedback_rows(agent)
        versions = []
        for k, v in sorted(e.versions.items(), reverse=True):
            ev = per.get(k)
            last = next((x for x in rel if k in (x["to_version"], x["from_version"])), None)
            problem = promote_problem(agent, k, root=root) if v.state == "candidate" else None
            versions.append({
                "version": k, "state": v.state, "parent": v.parent, "replaced": v.replaced,
                "created_at": _created(e, k, v), "changed_at": v.state_changed_at, "changed_by": last["actor"] if last else None,
                "run": v.run, "optimizer": v.optimizer, "optimizer_version": v.optimizer_version, "dataset_sha256": v.dataset_sha256,
                "cost_usd": v.cost_usd, "token_count": v.token_count, "token_model": v.token_model, "scores": v.scores,
                "models_passed": sorted(gated_models(v)), "frozen_change": bool(v.frozen_change),
                "safety_critical": safety_critical(agent, v, first_release(e)),
                "gate": None if not v.gate else {x: v.gate.get(x) for x in ("decision", "checks", "held_out", "red_team", "tokens_ok", "model",
                                                                            "parent_checks", "cases", "parent_cases")},
                "sha256": raw_sha256(agent, k, root),
                "promote": None if v.state != "candidate" else {"ok": problem is None, "reason": problem},
                "approval": approval_view(agent, k, v, who, first_release(e)),
                "evidence": None if ev is None else {
                    **{x: ev.get(x) for x in ("calls", "refused", "handoffs", "guard_flags", "to_person", "ended")},
                    "examples": [x for x in ev.get("examples") or [] if isinstance(x, dict) and CALL_ID.fullmatch(str(x.get("call_id")))],
                    "scorecard": scorecards(ev.get("call_ids") or [])},
                "feedback": [f for f in fb if f["version"] == k]})
        prev = e.versions[active].replaced if active else None
        can_rb = bool(prev and e.versions[prev].state == "retired")
        run = running_of(u, agent)
        return {"agent": agent, "active": active, "running": run, "health": status(root).get(agent, "unknown"),
                "pending_rollout": None if run is None or active is None else run != active, "writable": writable(root),
                "rollback": {"ok": can_rb, "to": prev if can_rb else None,
                             "reason": None if can_rb else "There is no previous live version to go back to."},
                "versions": versions, "releases": rel}

    @r.get("/prompts/{agent}")
    async def detail(agent: str, who: Subject = Depends(require("prompts.read"))):
        """Versions newest first with state, lineage, gate, models passed and evidence; feedback; release history.
        `evidence` says where the call counts came from: ok, off (no call-state) or unavailable."""
        u, status = await usage()
        out = await asyncio.to_thread(detail_sync, agent, u, who)
        return {**out, "evidence": status}

    def insights_sync(u: dict) -> list[dict]:
        """Per agent: the running version's counts and what is waiting. Numbers and closed codes only, no text and no call ids."""
        out = []
        for agent, e in registry().agents.items():
            run = running_of(u, agent)
            active = next((k for k, v in e.versions.items() if v.state == "active"), None)
            ev = next((i for i in u["items"] if isinstance(i, dict) and i.get("agent") == agent and i.get("version") == run), None) if run else None
            fb = [f for f in feedback_rows(agent) if f["version"] == run]
            score = scorecards(ev.get("call_ids") or []) if ev else None
            candidates = sum(v.state == "candidate" for v in e.versions.values())
            pending = None if run is None or active is None else run != active
            improve = sum(f["improve"] for f in fb)
            attention = [code for code, hit in (("candidate_waiting", candidates > 0), ("pending_rollout", pending is True), ("improve_flagged", improve > 0),
                                                ("scored_no", bool(score and score["items"]["no"]))) if hit]
            out.append({"agent": agent, "active": active, "running": run, "pending_rollout": pending, "candidates": candidates,
                        "evidence": None if ev is None else {x: ev.get(x) for x in ("calls", "refused", "handoffs", "guard_flags", "to_person")},
                        "scorecard": score, "feedback": {"total": len(fb), "improve": improve}, "attention": attention})
        return sorted(out, key=lambda a: (-len(a["attention"]), -((a["evidence"] or {}).get("calls") or 0), a["agent"]))

    @r.get("/insights/agents")
    async def insights_agents(_: Subject = Depends(require("insights.read"))):
        """Read only, for Home: one call-state usage read, then each agent's counts for the version the image runs. The counts come
        from call-state's newest audit tail (per call, not a date range), so `window` says "recent"."""
        u, status = await usage()
        return {"agents": await asyncio.to_thread(insights_sync, u), "evidence": status, "window": "recent"}

    @r.get("/prompts/{agent}/diff")
    def diff(agent: str, frm: str = Query(alias="from", pattern=r"^v[0-9]{3}$"), to: str = Query(pattern=r"^v[0-9]{3}$"),
             _: Subject = Depends(require("prompts.read"))):
        """The version files' text, line by line: op is same, add or del. The page shows it as plain text only."""
        e = registry(agent).agents[agent]
        if frm not in e.versions or to not in e.versions:
            raise ApiError(404, "not_found", "No such version.")
        a, b = read_raw(agent, frm, root).splitlines(), read_raw(agent, to, root).splitlines()
        lines = [{"op": {" ": "same", "+": "add", "-": "del"}[d[0]], "text": d[2:]} for d in difflib.ndiff(a, b) if d[0] != "?"]
        return {"from": frm, "to": to, "lines": lines[:DIFF_MAX], "truncated": len(lines) > DIFF_MAX}

    @r.post("/prompts/{agent}/versions/{v}/feedback", status_code=201)
    def add_feedback(agent: str, v: str, body: FeedbackBody, request: Request, who: Subject = Depends(require("prompts.feedback"))):
        """Feedback on one version: a closed reason code, a short masked note, the 'Improve this' flag, an optional call."""
        e = registry(agent).agents[agent]
        if v not in e.versions:
            raise ApiError(404, "not_found", "No such version.")
        ctx, note, at = request.app.state.ctx, one_line(body.note, NOTE_MAX), clock()
        audit(ctx, who.user.id, "prompts.feedback", f"prompt:{agent}/{v}", "success", "201", call_id=body.call_id, role=who.user.role)
        with tx(db) as c:
            fid = c.execute("INSERT INTO review_feedback(actor_type, actor_id, version, call_id, turn, source, code, note, score, improve, "
                            "author, author_role, at) VALUES('ai_agent',?,?,?,NULL,?,?,?,?,?,?,?,?)",
                            (agent, v, body.call_id, who.user.role, body.code, note, body.score, int(body.improve),
                             _staff(who.user), who.user.role, at)).lastrowid
        return {"id": fid, "version": v, "call_id": body.call_id, "code": body.code, "note": note, "score": body.score,
                "improve": body.improve, "author": _staff(who.user), "author_role": who.user.role, "at": at}

    async def guarded(request: Request, who: Subject, agent: str, v: str) -> tuple[str, bytes]:
        """Common to both releases: the names, a writable registry, If-Match equal to the file on disk. Returns (sha, raw body)."""
        try:
            check_names(agent, v)
        except ValueError:
            raise ApiError(404, "not_found", "No such version.") from None
        if not writable(root):
            await audit_off(request.app.state.ctx, who.user.id, "prompts.release", f"prompt:{agent}/{v}", "denied", "503", role=who.user.role)
            raise ApiError(503, "registry_read_only", "The prompt registry is read-only on this server, so nothing can be released here.")
        m = ETAG.fullmatch(request.headers.get("if-match", "").strip())
        if m is None:
            raise ApiError(428, "if_match_required", "Send If-Match with the version's sha256.")
        return m.group(1), await request.body()

    def check_sha(agent: str, v: str, sha: str) -> None:
        try:
            now = raw_sha256(agent, v, root)
        except ValueError:
            raise ApiError(404, "not_found", "No such version.") from None
        if now != sha:
            raise ApiError(412, "stale_version", "The version file changed. Reload and check it again.")

    def spend(request: Request, who: Subject, sha: str, raw: bytes, verb: str, res: str) -> float:
        """Spend the grant for this exact request, then the attempt row (fail closed: no row, no change)."""
        now = clock()
        stepup.require(db, who.user.id, who.sid, stepup.digest(who.user.name, "POST", request.url.path, sha, raw), now)
        audit(request.app.state.ctx, who.user.id, verb, res, "attempt", "ok", role=who.user.role)
        return now

    def outcome(request: Request, who: Subject, verb: str, res: str, result: str, reason: str) -> None:
        try:  # best effort: the registry has already changed, and the attempt row is written
            request.app.state.ctx.audit.write(who.user.id, verb, res, result, reason=reason, role=who.user.role)
        except Exception as e:
            log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))

    def record(agent, action, frm, to, who, reason, gsha, approvals, at) -> int:
        with tx(db) as c:
            return c.execute("INSERT INTO prompt_releases(agent, action, from_version, to_version, actor, role, reason, gate_sha, approvals, at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?)", (agent, action, frm, to, _staff(who.user), who.user.role, reason, gsha,
                                                           json.dumps(approvals), at)).lastrowid

    def promote_sync(request: Request, who: Subject, agent: str, v: str, sha: str, raw: bytes, body: PromoteBody) -> dict:
        ctx, res = request.app.state.ctx, f"prompt:{agent}/{v}"
        check_sha(agent, v, sha)
        e = registry(agent).agents[agent]
        if v not in e.versions:
            raise ApiError(404, "not_found", "No such version.")
        if problem := promote_problem(agent, v, root=root):  # before the password: a refused gate costs no step-up
            audit(ctx, who.user.id, "prompts.promote", res, "denied", "409", role=who.user.role)
            raise ApiError(409, "gate_refused", "The recorded gate does not allow this release.", {"problem": problem})
        now = spend(request, who, sha, raw, "prompts.promote", res)
        reason, me = one_line(body.reason, REASON_MAX), _staff(who.user)
        with _WRITE:
            if problem := promote_problem(agent, v, root=root):  # again under the lock: another release may have moved the active
                raise ApiError(409, "gate_refused", "The recorded gate does not allow this release.", {"problem": problem})
            entry = registry(agent).agents[agent]
            ver, prev = entry.versions[v], next((k for k, x in entry.versions.items() if x.state == "active"), None)
            gsha, approvals = gate_sha(ver.gate), []
            if safety_critical(agent, ver, first_release(entry)):
                rows = [x for x in approval_rows(agent, v) if (x[2], x[3]) == (sha, gsha)]
                requests = [x for x in rows if x[1] == "request"]
                if not requests or me in {x[4] for x in requests}:  # the first admin asks; asking twice adds nothing
                    if not requests:
                        with tx(db) as c:
                            c.execute("INSERT INTO prompt_approvals(agent, version, kind, version_sha, gate_sha, approver, at, stepup_at) "
                                      "VALUES(?,?,'request',?,?,?,?,?)", (agent, v, sha, gsha, me, now, now))
                    outcome(request, who, "prompts.promote", res, "pending", "202")
                    return {"status": "awaiting_approval", "needs": "second_admin", "requested_by": me}
                with tx(db) as c:
                    aid = c.execute("INSERT INTO prompt_approvals(agent, version, kind, version_sha, gate_sha, approver, at, stepup_at) "
                                    "VALUES(?,?,'approve',?,?,?,?,?)", (agent, v, sha, gsha, me, now, now)).lastrowid
                approves = [ApprovalRow(x[4], "browser", "approve", x[5], x[6], x[2], x[3]) for x in rows if x[1] == "approve"]
                approves.append(ApprovalRow(me, "browser", "approve", now, now, sha, gsha))
                req = satisfied(required_signers("R1", requests[0][4], frozenset(), "second_person"), approves,
                                author=requests[0][4], owner_os_user=None, version_sha=sha, gate_sha=gsha, now=now,
                                authors=frozenset(x[4] for x in requests))
                if not req.ok:
                    raise ApiError(409, "approval_missing", "The second-person rule is not met.", {"missing": list(req.missing)})
                approvals = [requests[0][0], aid]
            try:
                change_state(agent, v, "active", f"console release by {me} ({who.user.role}): {reason}"
                             + (f"; approvals {approvals}" if approvals else ""), gate=ver.gate, root=root)
            except ValueError as err:
                raise ApiError(409, "gate_refused", "The registry refused the release.", {"problem": str(err)}) from None
            except OSError:
                raise ApiError(503, "registry_read_only", "The prompt registry could not be written.") from None
            rid = record(agent, "promote", prev, v, who, reason, gsha, approvals, now)
        outcome(request, who, "prompts.promote", res, "success", "approved" if approvals else "ok")
        return {"status": "released", "release_id": rid, "from_version": prev, "to_version": v, "pending_rollout": True}

    @r.post("/prompts/{agent}/versions/{v}/promote", responses={202: {}, 403: {}, 409: {}, 412: {}, 428: {}, 503: {}})
    async def promote(agent: str, v: str, body: PromoteBody, request: Request, who: Subject = Depends(releaser)):
        """Make a candidate active. 403 step_up_required carries the challenge for this exact request. A safety-critical
        version answers 202 awaiting_approval for the first admin; a second, different admin's promote releases it."""
        sha, raw = await guarded(request, who, agent, v)
        out = await asyncio.to_thread(promote_sync, request, who, agent, v, sha, raw, body)
        return JSONResponse(out, status_code=202 if out["status"] == "awaiting_approval" else 200)

    def rollback_sync(request: Request, who: Subject, agent: str, v: str, sha: str, raw: bytes, body: RollbackBody) -> dict:
        res = f"prompt:{agent}/{v}"
        check_sha(agent, v, sha)
        e = registry(agent).agents[agent]
        if v not in e.versions or e.versions[v].state != "active":
            raise ApiError(409, "not_active", "Only the active version can be rolled back.")
        prev = e.versions[v].replaced
        if prev is None or e.versions[prev].state != "retired":
            raise ApiError(409, "no_previous", "There is no previous live version to go back to.")
        now = spend(request, who, sha, raw, "prompts.rollback", res)
        reason, me = one_line(body.reason, REASON_MAX), _staff(who.user)
        with _WRITE:
            try:
                rollback(agent, f"console rollback by {me} ({who.user.role}): {reason}", to_state=body.outcome, root=root)
            except ValueError as err:  # the target no longer matches its own gate (shared.md changed): a refusal, not a 500
                outcome(request, who, "prompts.rollback", res, "denied", "409")
                raise ApiError(409, "rollback_refused", "The registry refused the rollback.", {"problem": str(err)}) from None
            except OSError:
                raise ApiError(503, "registry_read_only", "The prompt registry could not be written.") from None
            rid = record(agent, "rollback", v, prev, who, reason, None, [], now)
        outcome(request, who, "prompts.rollback", res, "success", "ok")
        return {"status": "rolled_back", "release_id": rid, "from_version": v, "to_version": prev, "outcome": body.outcome,
                "pending_rollout": True}

    @r.post("/prompts/{agent}/versions/{v}/rollback", responses={403: {}, 409: {}, 412: {}, 428: {}, 503: {}})
    async def roll_back(agent: str, v: str, body: RollbackBody, request: Request, who: Subject = Depends(releaser)):
        """Re-activate the previous live version. `v` is the active one; it becomes retired, or rejected if asked."""
        sha, raw = await guarded(request, who, agent, v)
        return await asyncio.to_thread(rollback_sync, request, who, agent, v, sha, raw, body)

    @r.get("/calls/{call_id}/prompts")
    async def call_prompts(call_id: str, _: Subject = Depends(require("calls.watch"))):
        """The prompt versions the call's audit rows name ('Prompts used'); `status` as on /api/prompts."""
        if not CALL_ID.fullmatch(call_id):
            raise ApiError(404, "not_found", "Nothing was found here.")
        u, status = await usage(call_id)
        return {"items": [{"agent": i["agent"], "version": i["version"]} for i in u["items"] if isinstance(i, dict)
                          and isinstance(i.get("agent"), str) and isinstance(i.get("version"), str)
                          and re.fullmatch(r"[a-z][a-z_]{0,31}", i["agent"]) and re.fullmatch(r"v[0-9]{3}", i["version"])],
                "status": status}

    return r

