"""Routes of the job queue and the worker's port. All are machine routes: the peer identity is the subject.
`studio.job_work` (submit, status, claim, report, port) is for studio-assistant only; staff submit through the message route.
The worker is untrusted: a port call is refused unless it holds a running job for that session, and what it may write is narrowed here (no admin messages, no negative usage, one status)."""
from dataclasses import asdict, is_dataclass

from typing import Annotated

from pydantic import Field, StringConstraints

from synapse.audit.chain import AuditUnavailable
from synapse.studio.api.errors import ApiError
from synapse.studio.api.lifecycle import _actor as _staff_actor, _studio
from synapse.studio.assistant.store import ok_spend
from synapse.studio.blocks.common import NAME, Strict
from synapse.studio.jobs import KIND
from synapse.studio.ops import PROPOSER, Actor
from synapse.studio.store import StoreError


class SubmitBody(Strict):
    session: str
    message_id: int


class ClaimBody(Strict):
    kind: str


class ReportBody(Strict):
    status: str
    attempt: int | None = None
    reason: Annotated[str, StringConstraints(max_length=300)] | None = None  # why the worker gave up an eval
    results: dict[str, list[bool | dict]] | None = None  # an agent eval: scenario id to each trial's pass, or its detail


class PortBody(Strict):
    args: list = []


class ProposalRequestBody(Strict):
    """Findings the console collected from call results (masked text); the model sees them quoted, as data."""
    findings: list[Annotated[str, StringConstraints(min_length=1, max_length=400)]] = Field(min_length=1, max_length=20)


class ProposalBody(Strict):
    base_sha: str
    prompt: dict
    reason: str = Field(max_length=400)


EVAL_KIND = "agent_eval"  # its queue is the gate table: a queued gate is a waiting job
PROPOSAL_KIND = "agent_proposal"  # its queue is proposal_requests: one row per agent


def _actor(call) -> Actor:
    return Actor(call.subject.identity, "assistant", "browser", None)  # "shell" would audit as owner-cli


def _turns(call):
    if call.s.assistant is None:
        raise ApiError(503, "assistant_unavailable")
    return call.s.assistant.turns


def _guard(fn):
    try:
        return fn()
    except AuditUnavailable:
        raise ApiError(503, "studio_unavailable") from None  # nothing changed: the row is written first
    except StoreError as e:
        raise ApiError({"not_found": 404, "state": 409}.get(e.code, 422), {"not_found": "not_found", "state": "state_conflict"}.get(e.code, "bad_request")) from None


_STATE = {"queued": "queued", "running": "running", "unavailable": "failed", "abandoned": "failed"}  # any other final status: done


def _view(j) -> dict:
    return {"id": j.id, "session": j.session, "message_id": j.message_id, "status": j.status, "attempt": j.attempt,
            "state": _STATE.get(j.status, "done")}


def submit(call):
    from synapse.studio.routes import Reply
    call.authorize()
    svc, b = call.s.assistant, call.body
    if svc is None:
        raise ApiError(503, "assistant_unavailable")
    s = svc.store.session(b.session)
    page = svc.store.messages(b.session, after=b.message_id - 1, limit=1) if s else None
    if s is None or s.status != "open" or not page.items or page.items[0]["id"] != b.message_id or page.items[0]["role"] != "admin":
        raise ApiError(404, "not_found")
    jid = _guard(lambda: svc.turns.enqueue(b.session, b.message_id, identity=call.subject.identity))
    return Reply({"id": jid}, 202)


def status(call):
    from synapse.studio.routes import Reply
    call.authorize()
    j = _turns(call).get(call.path["jid"])
    if j is None:
        raise ApiError(404, "not_found")
    return Reply(_view(j))


def claim(call):
    from synapse.studio.routes import Reply
    call.authorize()
    if call.body.kind == EVAL_KIND:
        job = _studio(lambda: call.studio.claim_eval(subject=_actor(call)))
        return Reply({"job": None if job is None else {"id": f"{EVAL_KIND}:{job['name']}:{job['version']}", **job}})
    if call.body.kind == PROPOSAL_KIND:
        job = _studio(lambda: call.studio.claim_proposal(subject=_actor(call)))
        return Reply({"job": None if job is None else {"id": f"{PROPOSAL_KIND}:{job['name']}", **job}})
    if call.body.kind != KIND:
        raise ApiError(422, "bad_request")
    j = _guard(lambda: _turns(call).claim(call.body.kind, identity=call.subject.identity))
    return Reply({"job": None if j is None else _view(j)})


def report(call):
    from synapse.studio.routes import Reply
    call.authorize()
    kind, _, ref = call.path["jid"].partition(":")
    if kind == EVAL_KIND:
        name, _, version = ref.partition(":")
        if call.body.status == "heartbeat":  # the worker is alive: renew the lease; 409 once the job is gone or claimed again
            if call.body.results is not None or call.body.attempt is None or not _studio(lambda: call.studio.heartbeat_eval(name, version, call.body.attempt)):
                raise ApiError(409, "state_conflict")
            return Reply({"id": call.path["jid"], "state": "running"})
        if call.body.status not in ("done", "failed") or call.body.attempt is None:  # the final report is bound to the claim it finishes
            raise ApiError(422, "bad_request")
        _studio(lambda: call.studio.finish_eval(name, version, None if call.body.status == "failed" else call.body.results or {}, reason=call.body.reason, attempt=call.body.attempt, subject=_actor(call)))
        return Reply({"id": call.path["jid"], "state": "done"})
    if kind == PROPOSAL_KIND:
        if call.body.status not in ("done", "failed") or not NAME.fullmatch(ref):
            raise ApiError(422, "bad_request")
        _studio(lambda: call.studio.finish_proposal(ref, call.body.status == "done", subject=_actor(call)))
        return Reply({"id": call.path["jid"], "state": call.body.status})
    j = _guard(lambda: _turns(call).report(call.path["jid"], call.body.status, identity=call.subject.identity,
                                          attempt=call.body.attempt))
    return Reply(_view(j))


def _agent(call) -> str:
    if not NAME.fullmatch(call.path["name"]):
        raise ApiError(404, "not_found")
    return call.path["name"]


def proposal_base(call):
    """The live definition the improvement loop rewrites."""
    from synapse.studio.routes import Reply
    call.authorize()
    v = call.studio.store.active_version("agent", _agent(call))
    if v is None or v.disabled:
        raise ApiError(404, "not_found")
    return Reply({"version": v.version, "sha256": v.sha256, "body": v.body})


def proposal_request(call):
    """A staff member asks the improvement loop for a candidate of this agent, with the console's findings."""
    from synapse.studio.routes import Reply
    call.authorize()
    name = _agent(call)
    if call.studio.store.active_version("agent", name) is None:
        raise ApiError(404, "not_found")
    _studio(lambda: call.studio.request_proposal(name, call.body.findings, subject=_staff_actor(call)))
    return Reply({"agent": name, "state": "queued"}, 202)


def proposal(call):
    from synapse.studio.routes import Reply
    call.authorize()
    name, b = _agent(call), call.body
    actor = Actor(PROPOSER, "assistant", "browser", None)
    v = _studio(lambda: call.studio.propose(name, base_sha=b.base_sha, prompt=b.prompt, reason=b.reason, subject=actor))
    return Reply({"version": v.version, "state": v.state, "gate": call.studio.store.get_gate("agent", name, v.version).status}, 201)


# op -> (positional parameter names). Session ops carry the session id first and need a running job for it.
_OPS = {"session": 1, "history": 1, "add_message": 3, "add_usage": 3, "daily_tokens": 1, "set_status": 2, "staged_since": 2,
        "answered_since": 2, "heartbeat": 0, "spend": 0, "add_spend": 1}
_NO_JOB = {"daily_tokens", "heartbeat", "spend", "add_spend"}


def _ok_args(op: str, a: list) -> bool:
    if len(a) != _OPS[op]:
        return False
    if op == "add_message":
        return a[1] in ("assistant", "tool") and isinstance(a[2], dict)
    if op == "add_usage":
        return all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in a[1:])
    if op == "set_status":
        return a[1] == "limit"  # the worker closes a session only at a cap
    if op == "add_spend":
        return ok_spend(a[0])
    if op in ("staged_since", "answered_since"):
        return isinstance(a[1], int)
    return True


def port(call):
    from synapse.studio.routes import Reply
    call.authorize()
    svc, op, a = call.s.assistant, call.path["op"], call.body.args
    if svc is None:
        raise ApiError(503, "assistant_unavailable")
    if op not in _OPS or not _ok_args(op, a) or (_OPS[op] and op != "add_spend" and not isinstance(a[0], str)):
        raise ApiError(422, "bad_request")
    if op not in _NO_JOB and not svc.turns.running(a[0]):
        raise ApiError(409, "state_conflict")  # only the worker that holds this session's job may call
    out = _guard(lambda: getattr(svc.port, op)(*a))
    return Reply({"result": asdict(out) if is_dataclass(out) else out})


HANDLERS = {"job_submit": submit, "job_status": status, "job_claim": claim, "job_report": report, "port_call": port,
            "proposal_base": proposal_base, "proposal": proposal,
            "proposal_request": proposal_request}
