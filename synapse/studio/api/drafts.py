"""Staff review of one draft: read it whole. Submit, gate, approve and promote are the lifecycle routes
(synapse/studio/api/lifecycle.py)."""
from synapse.studio.api.errors import ApiError
from synapse.studio.store import StoreError, _check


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


def get(call):
    from synapse.studio.routes import Reply
    call.authorize()
    d = _draft(call)
    active = call.studio.store.active_version(d.kind, d.name)
    return Reply({"kind": d.kind, "name": d.name, "rev": d.rev, "body": d.body, "updated_by": d.updated_by,
                  "updated_at": d.updated_at.isoformat() if hasattr(d.updated_at, "isoformat") else d.updated_at,
                  "validation": d.last_validation, "active_version": active.version if active else None,
                  "waiting_version": call.studio.waiting_version(d.kind, d.name, d.body)})


HANDLERS = {"draft_get": get}
