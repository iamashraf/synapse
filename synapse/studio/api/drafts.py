"""Staff review of one draft: read it whole, and submit it as a candidate version. Approval and activation are not here: they
need a fresh step-up, a gate report and the approval rule (ops.approve, ops.activate), which no staff route serves yet.
Reply is imported inside each handler because routes.py imports this module while it is still being defined."""
from synapse.studio.api.errors import ApiError
from synapse.studio.blocks.common import Strict, version_sha
from synapse.studio.ops import Actor, Refused
from synapse.studio.store import RevConflict, StoreError, _check


class SubmitBody(Strict):
    expected_rev: int


def _draft(call):
    kind, name = call.path["kind"], call.path["name"]
    try:
        _check(kind, name)
    except StoreError:
        raise ApiError(404, "not_found") from None
    d = call.studio.store.get_draft(kind, name)
    if d is None:
        raise ApiError(404, "not_found")
    return d


def _waiting(call, d) -> str | None:
    """The candidate already made from exactly this body, if one waits; a second submit of it would only add a duplicate."""
    sha = version_sha(d.body)
    # shortcut: the first 100 versions only, and two clicks at once can both pass; a draft has a handful of versions
    page = call.studio.store.list_versions(d.kind, d.name, after=None, limit=100)
    return next((v.version for v in page.items if v.state == "candidate" and v.sha256 == sha), None)


def get(call):
    from synapse.studio.routes import Reply
    call.authorize()
    d = _draft(call)
    active = call.studio.store.active_version(d.kind, d.name)
    return Reply({"kind": d.kind, "name": d.name, "rev": d.rev, "body": d.body, "updated_by": d.updated_by,
                  "updated_at": d.updated_at.isoformat() if hasattr(d.updated_at, "isoformat") else d.updated_at,
                  "validation": d.last_validation, "active_version": active.version if active else None,
                  "waiting_version": _waiting(call, d)})


def submit(call):
    from synapse.studio.routes import Reply
    d = _draft(call)
    try:
        body = SubmitBody.model_validate_json(call.raw or b"{}")
    except ValueError:
        raise ApiError(422, "bad_request") from None
    owner = call.subject.user if call.subject.user in d.editors else d.updated_by
    call.authorize({"created_by": owner})
    if body.expected_rev == d.rev and _waiting(call, d) is not None:
        raise ApiError(409, "state_conflict")
    actor = Actor(call.subject.user, call.subject.role, "browser", call.subject.stepup_at)
    try:
        v = call.studio.submit(d.kind, d.name, expected_rev=body.expected_rev, subject=actor)
    except RevConflict as e:
        raise ApiError(412, "stale_revision", current_rev=e.current_rev) from None
    except Refused as e:
        raise (ApiError(400, "validation_failed", e.issues) if e.code == "invalid" else ApiError(409, "state_conflict")) from None
    return Reply({"kind": d.kind, "name": d.name, "version": v.version, "state": v.state})


HANDLERS = {"draft_get": get, "draft_submit": submit}
