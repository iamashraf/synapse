"""Human-in-the-loop tables in call-state's SQLite file: observer and staff interventions, and staff reviews of a pending action.

Every function takes the store's connection and runs inside the caller's transaction (call-state's `mutate`), so a row and
the call change it belongs to commit together. Ids, codes and wall-clock seconds only: no caller or model text.

A review row (`hitl_reviews`) is the one record for every human decision on a call. `kind` is "action" today (approve,
reject or edit a pending bank action); later kinds (a take-over hand-back, a field correction) reuse the claim, lease,
version, deadline and outcome columns, with their own closed `args`.
"""
import json
import secrets
import sqlite3

from synapse.callstate import pgconn
from synapse.interventions import COACH_NOTES

MAX_COACHES = 3  # per call, from any source
COACH_GAP_S = 20.0  # seconds between two coach notes on one call
COACH_FRESH_S = 120.0  # a coach note older than this is not offered to the assistant (stale guidance never lands)
OPEN = ("open", "claimed")
DECIDED = ("approved", "edited", "rejected")
REASON = {"approved": "review approved", "edited": "review edited", "rejected": "review rejected", "timeout": "review timeout",
          "cancelled": "review cancelled", "abandoned": "review abandoned", "superseded": "review superseded"}  # registered literals

INTERVENTIONS = """CREATE TABLE IF NOT EXISTS hitl_interventions(
    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL, kind TEXT NOT NULL, code TEXT, source TEXT NOT NULL,
    turn INT, at REAL NOT NULL)"""
REVIEWS = """CREATE TABLE IF NOT EXISTS hitl_reviews(
    id TEXT PRIMARY KEY, call_id TEXT NOT NULL, kind TEXT NOT NULL, tool TEXT NOT NULL, card_id TEXT, args TEXT NOT NULL,
    approvers TEXT NOT NULL, edit TEXT NOT NULL, opened_at REAL NOT NULL, deadline REAL NOT NULL, lease_s REAL NOT NULL,
    claimed_by TEXT, lease_until REAL, version INT NOT NULL, state TEXT NOT NULL, decided_by TEXT, decided_at REAL,
    consumed_at REAL)"""
_COLS = ("id", "call_id", "kind", "tool", "card_id", "args", "approvers", "edit", "opened_at", "deadline", "lease_s",
         "claimed_by", "lease_until", "version", "state", "decided_by", "decided_at", "consumed_at")


def init(conn: sqlite3.Connection) -> None:
    conn.execute(INTERVENTIONS)
    conn.execute(REVIEWS)
    conn.execute("CREATE INDEX IF NOT EXISTS hitl_interventions_call ON hitl_interventions(call_id, kind)")
    conn.execute("CREATE INDEX IF NOT EXISTS hitl_reviews_state ON hitl_reviews(state, call_id)")
    pgconn.add_rowid(conn, "hitl_reviews")  # newest first by insertion
    pgconn.add_unique(conn, "hitl_one_open_takeover", "hitl_reviews", "call_id", "kind = 'takeover' AND state IN ('open', 'claimed')")  # open_for's predicate


STAFF_CODE = {400: "bad_request", 403: "forbidden", 404: "conflict", 409: "conflict", 422: "bad_request", 429: "rate_limited",
              503: "unavailable"}


def staff_refusal(e):
    """A staff route's refusal in the fixed error body the console reads (staff_escalation's codes); the reason stays in the audit."""
    from fastapi import HTTPException

    from synapse.callstate.staff_escalation import Refused
    if isinstance(e, HTTPException) and not isinstance(e, Refused) and e.status_code in STAFF_CODE:
        return Refused(STAFF_CODE[e.status_code])
    return e


# --- interventions

def add_intervention(conn, call_id: str, kind: str, code: str | None, source: str, turn: int | None, at: float) -> int:
    return conn.execute("INSERT INTO hitl_interventions(call_id, kind, code, source, turn, at) VALUES(?,?,?,?,?,?) RETURNING id",
                        (call_id, kind, code, source, turn, at)).fetchone()[0]


def has_intervention(conn, call_id: str, kind: str, turn: int) -> bool:
    """An observer row for (call, kind, turn) exists: the dedupe key. Checked inside `mutate`, which serialises the call."""
    return conn.execute("SELECT 1 FROM hitl_interventions WHERE call_id=? AND kind=? AND turn=? AND source='observer' LIMIT 1",
                        (call_id, kind, turn)).fetchone() is not None


def coach_refusal(conn, call_id: str, now: float) -> str | None:
    """None when one more coach note may land on this call now; else a fixed reason. Counted in SQLite, so a restart keeps it."""
    n, last = conn.execute("SELECT COUNT(*), MAX(at) FROM hitl_interventions WHERE call_id=? AND kind='coach'", (call_id,)).fetchone()
    if n >= MAX_COACHES:
        return "coach limit"
    if last is not None and now - last < COACH_GAP_S:
        return "coach too soon"
    return None


def latest_coach(conn, call_id: str, now: float) -> dict | None:
    """The newest coach note still fresh: {seq, code}. The worker adds it once (it remembers the seq)."""
    r = conn.execute("SELECT id, code, at FROM hitl_interventions WHERE call_id=? AND kind='coach' ORDER BY id DESC LIMIT 1",
                     (call_id,)).fetchone()
    if r is None or now - r[2] > COACH_FRESH_S or r[1] not in COACH_NOTES:
        return None
    return {"seq": r[0], "code": r[1]}


# --- reviews

def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(zip(_COLS, r))
    for k in ("args", "approvers", "edit"):
        d[k] = json.loads(d[k])
    return d


def get(conn, rid: str) -> dict | None:
    return _row(conn.execute(f"SELECT {', '.join(_COLS)} FROM hitl_reviews WHERE id=?", (rid,)).fetchone())


def open_for(conn, call_id: str, kind: str = "action") -> dict | None:
    return _row(conn.execute(f"SELECT {', '.join(_COLS)} FROM hitl_reviews WHERE call_id=? AND kind=? AND state IN ('open','claimed') "
                             "ORDER BY opened_at DESC LIMIT 1", (call_id, kind)).fetchone())


def all_open(conn) -> list[dict]:
    """Open action reviews (the desk's approvals list); a take-over row is not a decision anyone else can make."""
    return [_row(r) for r in conn.execute(f"SELECT {', '.join(_COLS)} FROM hitl_reviews WHERE kind='action' AND state IN ('open','claimed') "
                                          "ORDER BY deadline")]


def open_review(conn, call_id: str, tool: str, card_id: str | None, args: dict, approvers: list[str], edit: list[str],
                now: float, deadline_s: float, lease_s: float) -> dict:
    rid = secrets.token_hex(8)
    conn.execute(f"INSERT INTO hitl_reviews({', '.join(_COLS)}) VALUES({','.join('?' * len(_COLS))})",
                 (rid, call_id, "action", tool, card_id, json.dumps(args), json.dumps(approvers), json.dumps(edit), now,
                  now + deadline_s, lease_s, None, None, 1, "open", None, None, None))
    return get(conn, rid)


def claimable(rev: dict, user: str, now: float) -> bool:
    """Open, or claimed by someone whose lease has lapsed, or already held by this user (a renewal)."""
    return rev["state"] in OPEN and now < rev["deadline"] and (
        rev["claimed_by"] in (None, user) or (rev["lease_until"] or 0) <= now)


def claim(conn, rev: dict, user: str, now: float) -> bool:
    """Compare-and-set on the version read: of two claims at once exactly one changes the row."""
    cur = conn.execute("UPDATE hitl_reviews SET state='claimed', claimed_by=?, lease_until=?, version=version+1 "
                       "WHERE id=? AND version=?", (user, now + rev["lease_s"], rev["id"], rev["version"]))
    return cur.rowcount == 1


def decide(conn, rev: dict, user: str, outcome: str, version: int, now: float, card_id: str | None = None,
           args: dict | None = None) -> bool:
    """Only the claimant, inside its lease, on the version it read. A decision is final."""
    if outcome not in DECIDED or rev["state"] != "claimed" or rev["claimed_by"] != user or (rev["lease_until"] or 0) <= now \
            or now >= rev["deadline"] or rev["version"] != version:
        return False
    cur = conn.execute("UPDATE hitl_reviews SET state=?, decided_by=?, decided_at=?, card_id=COALESCE(?, card_id), "
                       "args=COALESCE(?, args), version=version+1 WHERE id=? AND version=? AND state='claimed'",
                       (outcome, user, now, card_id, None if args is None else json.dumps(args), rev["id"], version))
    return cur.rowcount == 1


def close(conn, rid: str, outcome: str, now: float) -> bool:
    """An open review ends without a staff decision (timeout, cancelled, abandoned, superseded). A decided one is untouched."""
    cur = conn.execute("UPDATE hitl_reviews SET state=?, decided_at=?, version=version+1 WHERE id=? AND state IN ('open','claimed')",
                       (outcome, now, rid))
    return cur.rowcount == 1


def consume(conn, rid: str, now: float) -> bool:
    """The approval is single use: the action that runs on it marks it, once."""
    cur = conn.execute("UPDATE hitl_reviews SET consumed_at=?, version=version+1 WHERE id=? AND state IN ('approved','edited') "
                       "AND consumed_at IS NULL", (now, rid))
    return cur.rowcount == 1


def unused_for(conn, call_id: str, kind: str = "action") -> list[str]:
    return [r[0] for r in conn.execute("SELECT id FROM hitl_reviews WHERE call_id=? AND kind=? AND state IN ('approved','edited') "
                                       "AND consumed_at IS NULL", (call_id, kind))]


def latest_for(conn, call_id: str, rid: str) -> dict | None:
    """The review `rid` if it belongs to this call (a worker asks only about its own)."""
    rev = get(conn, rid)
    return rev if rev is not None and rev["call_id"] == call_id else None


def void_unused(conn, rid: str, now: float) -> None:
    """A decided approval whose pending action is gone can never be used: mark it consumed without a run."""
    conn.execute("UPDATE hitl_reviews SET consumed_at=?, version=version+1 WHERE id=? AND state IN ('approved','edited') "
                 "AND consumed_at IS NULL", (now, rid))


# --- a take-over (kind "takeover"): the claim is the lease that makes the first taker win; the hand-back is the decision
# (state "handed_back", args the closed summary). The escalation row's own grace (media lost, heartbeat) bounds a taker who
# never joins or leaves, so the row has no deadline of its own: it closes when that person no longer holds the call.

TAKEOVER_LEASE_S = 30.0  # a second take-over of the same call is refused this long after the first
FIX_LIMIT = 3  # field corrections per call: each one costs the caller another read-back


def _insert(conn, call_id, kind, tool, card_id, args, user, now, lease_s, state) -> dict:
    rid = secrets.token_hex(8)
    conn.execute(f"INSERT INTO hitl_reviews({', '.join(_COLS)}) VALUES({','.join('?' * len(_COLS))})",
                 (rid, call_id, kind, tool, card_id, json.dumps(args), "[]", "[]", now, now, lease_s, user,
                  now + lease_s if state == "claimed" else None, 1, state, user if state != "claimed" else None,
                  now if state != "claimed" else None, None))
    return get(conn, rid)


def take(conn, call_id: str, user: str, now: float, owner: str | None = None) -> dict | None:
    """The take-over claim: a new row, or the call's open one re-claimed once its holder's lease has lapsed, by the holder, or when
    the holder no longer owns the call (`owner`: who holds the live escalation now; a lost room hands back without a mutate).
    None: another person took this call less than TAKEOVER_LEASE_S ago. A compare-and-set, so of two at once one wins."""
    rev = open_for(conn, call_id, "takeover")
    if rev is None:
        return _insert(conn, call_id, "takeover", "takeover", None, {}, user, now, TAKEOVER_LEASE_S, "claimed")
    if rev["claimed_by"] not in (user, None) and rev["claimed_by"] == owner and (rev["lease_until"] or 0) > now:
        return None
    cur = conn.execute("UPDATE hitl_reviews SET claimed_by=?, lease_until=?, version=version+1 WHERE id=? AND version=?",
                       (user, now + rev["lease_s"], rev["id"], rev["version"]))
    return get(conn, rev["id"]) if cur.rowcount == 1 else None


def hand_back(conn, call_id: str, user: str, summary: dict, now: float) -> dict:
    """The hand-back with its closed summary: the taker's open row is decided, or (a person who accepted an escalation) a new
    row is written already decided. Single use: the newest one is what the assistant reads."""
    rev = open_for(conn, call_id, "takeover")
    if rev is not None and rev["claimed_by"] == user:
        conn.execute("UPDATE hitl_reviews SET state='handed_back', args=?, decided_by=?, decided_at=?, version=version+1 WHERE id=?",
                     (json.dumps(summary), user, now, rev["id"]))
        return get(conn, rev["id"])
    return _insert(conn, call_id, "takeover", "takeover", None, summary, user, now, 0.0, "handed_back")


def latest_hand_back(conn, call_id: str) -> dict | None:
    return _row(conn.execute(f"SELECT {', '.join(_COLS)} FROM hitl_reviews WHERE call_id=? AND kind='takeover' AND state='handed_back' "
                             "ORDER BY decided_at DESC, rowid DESC LIMIT 1", (call_id,)).fetchone())


# --- a field correction (kind "field_fix"): one staff decision, written decided ("edited"); `args` name the field and the old
# and new values as the call's own handles. It stays unused until the caller confirms the new value (consume) or the pending
# action it corrected is gone (void_unused).

def add_fix(conn, call_id: str, tool: str, card_id: str, args: dict, user: str, now: float) -> dict:
    return _insert(conn, call_id, "field_fix", tool, card_id, args, user, now, 0.0, "edited")


def fixes(conn, call_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM hitl_reviews WHERE call_id=? AND kind='field_fix'", (call_id,)).fetchone()[0]


def open_fix(conn, call_id: str) -> dict | None:
    """The newest correction the caller has not confirmed yet."""
    return _row(conn.execute(f"SELECT {', '.join(_COLS)} FROM hitl_reviews WHERE call_id=? AND kind='field_fix' AND consumed_at IS NULL "
                             "ORDER BY rowid DESC LIMIT 1", (call_id,)).fetchone())


def usable(rev: dict | None, card_id: str | None) -> bool:
    """The gate: an approval (or an edit) not yet used, for the card the pending action names."""
    return rev is not None and rev["state"] in ("approved", "edited") and rev["consumed_at"] is None and rev["card_id"] == card_id


def drop_payloads(conn, where: str, params: tuple) -> int:
    """Erase the payload (the read-back and the caller's own words) of the action reviews `where` selects; the decision, the
    reviewer's feedback and the row stay. Returns how many rows changed."""
    n = 0
    for rid, raw in conn.execute(f"SELECT id, args FROM hitl_reviews WHERE kind='action' AND {where}", params).fetchall():
        args = json.loads(raw)
        if args.pop("payload", None) is not None:
            n += conn.execute("UPDATE hitl_reviews SET args=? WHERE id=?", (json.dumps(args), rid)).rowcount
    return n


def feedback(conn, call_id: str) -> list[dict]:
    """The decided reviews of a call that carry a reviewer's reason or note, oldest first, for Explain."""
    rows = conn.execute(f"SELECT {', '.join(_COLS)} FROM hitl_reviews WHERE call_id=? AND kind='action' AND state IN "
                        "('approved','edited','rejected') ORDER BY decided_at", (call_id,)).fetchall()
    out = []
    for rev in map(_row, rows):
        if fb := (rev["args"] or {}).get("feedback"):
            out.append({"at": rev["decided_at"], "tool": rev["tool"], "outcome": rev["state"], **fb})
    return out
