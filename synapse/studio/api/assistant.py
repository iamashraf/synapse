"""Routes of the builder assistant. The rows are in synapse/studio/routes.py; these are their handlers.
The studio never imports the worker or a model client: with the assistant container down, only these routes answer 503."""
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Any, Protocol

from pydantic import ValidationError

from synapse.studio.api.errors import ApiError
from synapse.studio.assistant.intake import intake, parse_message
from synapse.studio.assistant.limits import AssistantLimits
from synapse.studio.assistant.overlay import promote_order
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.tools import current_role, from_wire
from synapse.studio.blocks.common import Strict
from synapse.studio.store import StoreError

IDENTITY = "studio-assistant"
HEARTBEAT_MAX_S = 30.0
LIMITS = AssistantLimits.from_env()


class Turns(Protocol):
    """The job queue, seen from the studio: enqueue a turn, and ask whether a worker holds a job for a session."""

    def enqueue(self, session: str, message_id: int) -> str: ...

    def running(self, session: str) -> bool: ...


@dataclass(frozen=True)
class AssistantServices:
    store: AssistantStore
    staging: Staging
    port: Any  # a worker.Port in process (LocalPort); calls a tool as the session's admin
    turns: Turns
    roles: Callable[[str], str | None]  # a user's role now; None when no longer staff


class AcceptBody(Strict):
    change_ids: list[str]
    if_match_rev: int


class ToolBody(Strict):
    session: str
    args: dict


def _svc(call) -> AssistantServices:
    if call.s.assistant is None:
        raise ApiError(503, "assistant_unavailable")
    return call.s.assistant


def _json(call, model=None):
    try:
        data = json.loads(call.raw or b"{}")
        return data if model is None else model.model_validate(data)
    except (ValueError, ValidationError):
        raise ApiError(422, "bad_request") from None


def _mine(call, sid: str):
    """The admin's own session, or 404: a session of someone else looks like a missing one."""
    s = _svc(call).store.get_session(sid, user=call.subject.user)
    if s is None:
        raise ApiError(404, "not_found")
    call.authorize({"session_user": s.user})
    return s


def _view(s) -> dict:
    return {"id": s.id, "status": s.status, "turns": s.turns, "tokens": s.tokens, "created_at": s.created_at,
            "last_at": s.last_at, "limits": {k: v for k, v in asdict(LIMITS).items() if not k.endswith("_soft")}}  # the soft limits only observe; the capture shape stays


def _age(call):
    svc = _svc(call)
    return svc.store.heartbeat_age(svc.store._clock())


def session_create(call):
    from synapse.studio.routes import Reply
    call.authorize({"session_user": call.subject.user})
    try:
        s = _svc(call).store.create_session(call.subject.user, call.subject.role)
    except StoreError:
        raise ApiError(429, "rate_limited") from None
    return Reply(_view(s), 201)


def session_get(call):
    from synapse.studio.routes import Reply
    return Reply(_view(_mine(call, call.path["sid"])))


def session_end(call):
    from synapse.studio.routes import Reply
    s = _mine(call, call.path["sid"])
    return Reply(_view(_svc(call).store.close(s.id)))


def message_post(call):
    from synapse.studio.routes import Reply
    s = _mine(call, call.path["sid"])
    if s.status != "open":
        raise ApiError(409, "state_conflict")
    try:
        msg = parse_message(json.loads(call.raw))
    except ValueError:
        raise ApiError(400, "bad_request") from None
    taken = intake(msg)  # a secret raises 400 here, before anything is stored
    age = _age(call)
    if age is None or age > HEARTBEAT_MAX_S:
        raise ApiError(503, "assistant_unavailable")
    svc = _svc(call)
    mid = svc.store.add_admin_message_unless_pending(s.id, taken.payload())
    if mid is None:
        raise ApiError(409, "state_conflict")
    svc.turns.enqueue(s.id, mid)
    return Reply({"message_id": mid}, 202)


def messages(call):
    from synapse.studio.routes import Reply
    s = _mine(call, call.path["sid"])
    q = call.request.query_params
    try:
        # no `after`: the newest page, so a chat past one page still shows its latest reply
        page = _svc(call).store.messages(s.id, after=int(q.get("after", 0)), limit=int(q.get("limit", 25)), newest="after" not in q)
    except ValueError:
        raise ApiError(422, "bad_request") from None
    items = []
    for m in page.items:
        p = m["payload"]
        if m["role"] == "admin":
            items.append({"id": m["id"], "role": "admin", "text": p.get("text", ""),
                          "attachments": [a["name"] for a in p.get("attachments", [])]})
        elif m["role"] == "assistant":
            items.append({"id": m["id"], "role": "assistant", "text": p.get("say", ""), "code": p.get("code"),
                          **({"value": p["value"]} if "value" in p else {})})
        elif m["role"] == "tool":
            items.append({"id": m["id"], "role": "tool", "text": p.get("tool", ""), "code": p.get("code"), "ok": p.get("ok", True)})
    return Reply({"items": items, "next": page.next})


def proposals(call):
    from synapse.studio.routes import Reply
    s = _mine(call, call.path["sid"])
    items = _svc(call).staging.proposals(call.subject, s.id)
    order = promote_order((p["kind"], p["name"]) for p in items
                          if p["status"] == "accepted" and _svc(call).staging.store.get_draft(p["kind"], p["name"]) is not None)
    return Reply({"items": items, "promote_order": [{"kind": k, "name": n} for k, n in order]})


def proposal(call):
    from synapse.studio.routes import Reply
    s = _mine(call, call.path["sid"])
    found = _svc(call).staging.proposals(call.subject, s.id, call.path["pid"])
    if not found:
        raise ApiError(404, "not_found")
    return Reply(found[0])


def _own_proposal(call):
    s = _mine(call, call.path["sid"])
    if not _svc(call).staging.proposals(call.subject, s.id, call.path["pid"]):
        raise ApiError(404, "not_found")


def accept(call):
    from synapse.studio.routes import Reply
    _own_proposal(call)
    body = _json(call, AcceptBody)
    draft = _svc(call).staging.accept(call.subject, call.path["pid"], body.change_ids, if_match_rev=body.if_match_rev)
    return Reply({"kind": draft.kind, "name": draft.name, "rev": draft.rev})


def reject(call):
    from synapse.studio.routes import Reply
    _own_proposal(call)
    _svc(call).staging.reject(call.subject, call.path["pid"])
    return Reply({"status": "rejected"})


def confirm(call):
    from synapse.studio.routes import Reply
    s = _mine(call, call.path["sid"])
    svc = _svc(call)
    if not svc.staging.in_session("assistant_gate_requests", call.path["rid"], s.id, call.subject):
        raise ApiError(404, "not_found")
    return Reply(svc.staging.confirm_gate_request(call.subject, call.path["rid"]))


def tool(call):
    from synapse.studio.routes import Reply
    svc = _svc(call)
    if call.subject.identity != IDENTITY:
        call.authorize({"session_user": None})  # denied and audited; staff never use the tool route
        raise ApiError(403, "forbidden")
    body = _json(call, ToolBody)
    s = svc.store.session(body.session)
    if s is None:
        raise ApiError(404, "not_found")
    if not svc.turns.running(s.id):
        raise ApiError(409, "state_conflict")  # only the worker that holds this session's job may call
    role = current_role(svc.roles, s.user)
    if role is None:
        svc.port.audit_denied(s.id, call.path["tool"], body.args)
        raise ApiError(403, "forbidden")
    call.subject = replace(call.subject, user=s.user, role=role)  # the admin's role now, through the intersection
    call.authorize({"session_user": s.user})
    res = svc.port.call_tool(s.id, from_wire(call.path["tool"]), body.args)
    return Reply({"ok": res.ok, "data": res.data, "code": res.code})


def status(call):
    from synapse.studio.routes import Reply
    call.authorize()
    age = _age(call) if call.s.assistant is not None else None
    return Reply({"up": age is not None and age <= HEARTBEAT_MAX_S, "heartbeat_age_s": age})


HANDLERS = {
    "assistant_session_create": session_create, "assistant_session_get": session_get, "assistant_session_end": session_end,
    "assistant_message_post": message_post, "assistant_messages": messages, "assistant_proposals": proposals,
    "assistant_proposal": proposal, "assistant_accept": accept, "assistant_reject": reject, "assistant_confirm": confirm,
    "assistant_tool": tool, "assistant_status": status,
}
