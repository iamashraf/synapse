"""Review routes (plan 36 Task 5). Only the owner shell co-sign is here: `scripts/studio.sh cosign` posts to it as
identity owner-cli. The signer is the configured owner (STUDIO_OWNER_OS_USER), never a name from the body."""
from typing import Literal

from pydantic import Field

from synapse.studio.api.errors import ApiError
from synapse.studio.audit import StudioUnavailable
from synapse.studio.blocks.common import NAME, VERSION, Strict
from synapse.studio.ops import Actor, Refused
from synapse.studio.store import KINDS, StoreError


class CosignBody(Strict):
    kind: Literal[KINDS]
    name: str = Field(pattern=f"^{NAME.pattern}$")
    version: str = Field(pattern=f"^{VERSION.pattern}$")
    sha: str = Field(pattern="^[0-9a-f]{64}$")


_REFUSED = {"not_permitted": (403, "forbidden"), "hash": (412, "stale_hash")}  # any other refusal: the version's state


def cosign(call):
    from synapse.studio.routes import Reply
    call.authorize()
    owner, b = call.studio.owner, call.body
    if owner is None:  # no owner configured: nobody can co-sign
        raise ApiError(403, "forbidden")
    try:
        req = call.studio.cosign(b.kind, b.name, b.version, sha=b.sha, subject=Actor(owner, "owner", "shell", None))
    except Refused as e:
        raise ApiError(*_REFUSED.get(e.code, (409, "state_conflict"))) from None
    except StoreError as e:
        raise ApiError(*((404, "not_found") if e.code == "not_found" else (409, "state_conflict"))) from None
    except StudioUnavailable:  # nothing changed: the row is written first
        raise ApiError(503, "studio_unavailable") from None
    return Reply({"ok": True, "version": b.version, "requirement": {"ok": req.ok, "missing": list(req.missing)}})


HANDLERS = {"cosign": cosign}
