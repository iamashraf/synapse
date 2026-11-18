"""If-Match: the draft revision or the version sha, quotes stripped and pattern-checked."""
import re
from typing import Literal

from fastapi import Request

from synapse.studio.api.errors import ApiError

_PATTERN = {"rev": re.compile(r"[0-9]{1,9}"), "sha": re.compile(r"[0-9a-f]{64}")}


def require_if_match(request: Request, *, kind: Literal["rev", "sha"]) -> str:
    raw = request.headers.get("if-match")
    if raw is None:
        raise ApiError(428, "precondition_required")
    value = raw.strip().strip('"')
    if not _PATTERN[kind].fullmatch(value):
        raise ApiError(422, "bad_request")
    return value
