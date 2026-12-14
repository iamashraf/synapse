"""Staff token check for the call-state staff routes: one fixed token from a mode-600 file, never printed."""
import hmac
import logging
import os
from collections.abc import Callable

from fastapi import Header, HTTPException

from synapse.callstate.ctx import Ctx
from synapse.providers.config import ConfigError
from synapse.providers.secrets import read_secret_file
from synapse.tracing import staff_authed

MIN_LEN = 32
FOLD_SECONDS = 60  # one refusal audit row per window, so a flood of bad requests cannot grow the log
log = logging.getLogger(__name__)


def _read() -> tuple[str | None, str]:
    """The staff token from STAFF_TOKEN_FILE and, when there is none, the reason alone (never the content)."""
    path = os.environ.get("STAFF_TOKEN_FILE", "")
    if not path:
        return None, "STAFF_TOKEN_FILE is not set"
    try:
        token = read_secret_file(path, entry="STAFF_TOKEN_FILE").reveal()
    except ConfigError as e:
        return None, getattr(e, "why", "cannot be read")
    return (token, "") if len(token) >= MIN_LEN else (None, f"token is shorter than {MIN_LEN} characters")


def read_token() -> str | None:
    """The staff token from STAFF_TOKEN_FILE, or None when the file is unset, unreadable or too short."""
    return _read()[0]


def staff_auth(ctx: Ctx) -> Callable:
    token, why = _read()
    if token is None:
        log.warning("staff routes unavailable: STAFF_TOKEN_FILE: %s", why)
    want = token.encode() if token else None
    last = [float("-inf")]

    def check(x_staff_token: str = Header("")) -> None:
        if want is None:
            raise HTTPException(503, "staff access unavailable")
        got = x_staff_token.encode()
        if len(got) != len(want) or not hmac.compare_digest(got, want):
            if (now := ctx.wall()) - last[0] >= FOLD_SECONDS:
                last[0] = now
                ctx.audit(None, "staff", "refused", "forbidden")
            raise HTTPException(403, "forbidden")
        staff_authed()  # this call request's moment spans may now join the call's trace

    check.token = token  # the token this check was built with: the routes mask exactly it
    return check
