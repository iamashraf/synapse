"""Who a staff id is, shown to the viewer; and the name a console user's action is recorded under in another service."""
import re

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from synapse.guard import mask_display
from synapse.ids import STAFF_ID

from .auth import Subject, _ctx, require
from .users_api import sees

APPROVER = re.compile(r"[a-z][a-z0-9_.-]{1,40}")   # the knowledge service's approver and reviewer pattern
MAX_IDS = 50


def approver_name(user) -> str:
    """The user's staff id (it matches the approver pattern)."""
    return user.staff_id


def visible(ctx, viewer, ids) -> dict[str, str]:
    """{staff_id: login name, masked} for the staff ids the viewer may see (`sees`). Any other id, and any string that
    is not a staff id, is left out: the caller shows the id itself. A login name is half a credential pair, so this is
    the only place the console turns an id into a name."""
    want = {i for i in ids if isinstance(i, str) and STAFF_ID.fullmatch(i)}
    return {u.staff_id: mask_display(u.name) for u, _st, _at in ctx.users.all() if u.staff_id in want and sees(ctx, viewer, u)}


def name_persons(ctx, viewer, items: list[dict], key: str = "person") -> list[dict]:
    """Each item's `key` (a staff id call-state stamped) becomes the name the viewer may see, else stays the id."""
    names = visible(ctx, viewer, [i.get(key) for i in items])
    return [{**i, key: names.get(i.get(key), i.get(key))} for i in items]


class People(BaseModel):
    names: dict[str, str]


def build_router() -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.get("/people", response_model=People)
    def people(request: Request, ids: str = Query("", max_length=MAX_IDS * 20), who: Subject = Depends(require("people.read"))):
        """The names of up to 50 staff ids, for the ones the viewer may see. Unknown, hidden and malformed ids are left out alike."""
        listed = ids.split(",")[:MAX_IDS] if ids else []
        return {"names": visible(_ctx(request), who.user, listed)}
    return r
