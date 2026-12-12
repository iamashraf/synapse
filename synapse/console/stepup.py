"""Step-up grants: one password re-check pays for one exact request, by the same person in the same session, within TTL.

A guarded route that needs a step-up answers 403 step_up_required with `challenge`, the digest of the request it refused.
The person re-enters the password (POST /api/studio/stepup {password, challenge}); `mint` stores a grant for that digest.
The browser sends the same request again, and the route calls `consume`, which removes the grant. Nothing secret reaches
the browser or the store: the grant is keyed by the session id's SHA-256 (as sessions are) and the digest is of the request.
Reusable by any console route: `digest(...)` then `consume(...)`."""
import hashlib
import hmac
import json
from pathlib import Path

from .errors import ApiError
from .sessions import _h
from .store import tx

TTL = 120.0  # seconds from the password check to the request it pays for


def digest(staff_id: str, method: str, path: str, if_match: str, body: bytes) -> str:
    """The request a grant pays for: who, which route and target, which version (If-Match) and exactly which body."""
    fields = {"user": staff_id, "method": method.upper(), "path": path, "if_match": if_match,
              "body": hashlib.sha256(body).hexdigest()}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def mint(db: Path, user_id: int, sid: str, challenge: str, now: float) -> None:
    """One grant per session: a new password check replaces the old grant."""
    with tx(db) as c:
        c.execute("DELETE FROM stepup_grants WHERE expires_at <= ?", (now,))
        c.execute("INSERT OR REPLACE INTO stepup_grants VALUES(?,?,?,?)", (_h(sid), user_id, challenge, now + TTL))


def consume(db: Path, user_id: int, sid: str, challenge: str, now: float) -> bool:
    """True once for a live grant of this user, session and digest; the grant is gone after. A grant for another request stays."""
    with tx(db) as c:
        row = c.execute("SELECT user_id, digest, expires_at FROM stepup_grants WHERE sid_hash=?", (_h(sid),)).fetchone()
        if row is None:
            return False
        uid, want, until = row
        if until <= now:
            c.execute("DELETE FROM stepup_grants WHERE sid_hash=?", (_h(sid),))
            return False
        if uid != user_id or not hmac.compare_digest(want.encode(), challenge.encode()):
            return False
        c.execute("DELETE FROM stepup_grants WHERE sid_hash=?", (_h(sid),))
        return True


def require(db: Path, user_id: int, sid: str, challenge: str, now: float) -> None:
    """For a console-local route that needs a step-up itself: spend the grant, or answer 403 step_up_required with the
    challenge the page sends back with the password."""
    if not consume(db, user_id, sid, challenge, now):
        raise ApiError(403, "step_up_required", "Enter your password again to do this.", {"challenge": challenge})
