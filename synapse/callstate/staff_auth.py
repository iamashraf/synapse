"""Staff token check for the call-state staff routes: one fixed token from a mode-600 file, never printed."""
import hmac
import os
from collections.abc import Callable

from fastapi import Header, HTTPException

from synapse.callstate.ctx import Ctx
from synapse.providers.config import ConfigError
from synapse.providers.secrets import read_secret_file

MIN_LEN = 32


def read_token() -> str | None:
    """The staff token from STAFF_TOKEN_FILE, or None when the file is unset, unreadable or too short."""
    path = os.environ.get("STAFF_TOKEN_FILE", "")
    if not path:
        return None
    try:
        token = read_secret_file(path, entry="STAFF_TOKEN_FILE").reveal()
    except ConfigError:
        return None
    return token if len(token) >= MIN_LEN else None


def staff_auth(ctx: Ctx) -> Callable:
    token = read_token()
    want = token.encode() if token else None

    def check(x_staff_token: str = Header("")) -> None:
        if want is None:
            raise HTTPException(503, "staff access unavailable")
        got = x_staff_token.encode()
        if len(got) != len(want) or not hmac.compare_digest(got, want):
            ctx.audit(None, "staff", "refused", "forbidden")
            raise HTTPException(403, "forbidden")

    return check
