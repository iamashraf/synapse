"""python -m synapse.console seed [--rotate] [--forget] [--out ROSTER]: the demo roster of console users.

Passwords and invite codes are random and go ONLY into the mode-0600 roster file (default secrets/demo-roster.md, written
through synapse.seedfile). The roster is written FIRST, holding only the secrets already in effect; it gets each new
secret only once that account's change is made, so a failed run leaves it true. Output is the roster
path, counts, user names and staff ids: never a password, an invite code, part of one or a hash. Refuses outside the
plain-HTTP demo posture.
"""
import json
import logging
import os
import sys
import time
from pathlib import Path

from synapse import seedfile
from .audit import JsonlAudit
from .store import init
from .users import Users, generate_password, new_invite_code

log = logging.getLogger("synapse.console")
ROSTER_DEFAULT = "secrets/demo-roster.md"
CREDENTIALS_NOTE = "The callers' credentials are in results/stack/seed-credentials.txt (a separate file, never merged with this one)."
HEADER = "| name | roles | staff_id | team | password | invite code |"
ACTIVE = ([(f"demo-admin-{i}", ("admin",)) for i in (1, 2)] + [(f"demo-sup-{i}", ("supervisor",)) for i in (1, 2, 3)]
          + [(f"demo-agent-{i}", ("agent",)) for i in range(1, 9)]
          + [("demo-admin-sup", ("admin", "supervisor")), ("demo-agent-sup", ("agent", "supervisor"))])
INVITED = [("demo-invite-sup", ("supervisor",)), ("demo-invite-agent", ("agent",))]
TEAMS = ("Team Alpha", "Team Bravo", "Team Charlie")  # owned by demo-sup-1..3
TEAM_OF = {**{f"demo-sup-{i}": TEAMS[i - 1] for i in (1, 2, 3)}, **{f"demo-agent-{i}": TEAMS[(i - 1) // 3] for i in range(1, 9)},
           "demo-agent-sup": TEAMS[0]}
OLD = ("demo-admin", "demo-supervisor")  # 8986f83 accounts: disabled, never re-enabled
ADOPT = ("demo-agent-1", "demo-agent-2", "demo-agent-3")  # 8986f83 names that the roster reuses: unmarked ones are adopted
ACTOR = "seed"


def posture() -> str | None:
    """The environment variable to blame when the demo posture is wrong, else None. The one check for seed, serve and enable.

    shortcut: this reads the calling process's own environment, so `seed` run with demo variables against the data dir
    of a server started without them is not caught here (serve refuses at its next start); upgrade by recording the
    posture in the data dir when serve starts and checking that.
    """
    env = os.environ
    for var in ("SYNAPSE_DEMO_SEED", "CONSOLE_INSECURE_LOOPBACK_COOKIES"):
        if env.get(var) != "1":
            return var
    if env.get("SYNAPSE_REQUIRE_TLS", "") not in ("", "0"):  # an allowlist: any other value, even "true", is a TLS posture
        return "SYNAPSE_REQUIRE_TLS"
    if env.get("SYNAPSE_ENV", "").strip().lower() not in ("", "dev", "demo", "local", "test"):
        return "SYNAPSE_ENV"
    return None


def _parse(text: str) -> dict[str, tuple[str, str]]:
    """name -> (password, invite code) from a roster's table rows."""
    out = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 6 and cells[0] not in ("name",) and not set(cells[0]) <= set("-: "):
            out[cells[0]] = (cells[4], cells[5])
    return out


def _render(users: Users, secrets_by_name: dict) -> str:
    rows = [CREDENTIALS_NOTE, "", HEADER, "|---|---|---|---|---|---|"]
    for name, roles in ACTIVE + INVITED:
        uid, (pw, code) = users.find(name), secrets_by_name.get(name, ("", ""))
        u = users.get_any(uid) if uid else None
        team = users.team_of(uid) if uid else None
        rows.append(f"| {name} | {'+'.join(roles)} | {u.staff_id if u else ''} | {team[1] if team else ''} | {pw} | {code} |")
    return "\n".join(rows) + "\n"


class _Acts:
    """An audit row pair (attempt, then outcome) around each seed change; the actor is `seed`."""

    def __init__(self, users: Users, audit):
        self.users, self.audit, self.done = users, audit, set()

    def res(self, name: str) -> str:
        uid = self.users.find(name)
        return f"user:{self.users.get_any(uid).staff_id}" if uid else "user"  # a user not yet created has no staff id

    def do(self, action: str, name: str, fn, reason: str):
        self.audit.write(ACTOR, action, self.res(name), "attempt", reason="ok")
        try:
            out = fn()
        except Exception:
            try:
                self.audit.write(ACTOR, action, self.res(name), "failure", reason="change_failed")  # a closed code: never the exception's text
            except Exception as e:  # the attempt row is on file; the caller reports the error it re-raises
                print(f"the failure audit row was not written: {type(e).__name__}", file=sys.stderr)
            raise
        self.done.add(name)  # made, even if the success row below fails
        self.audit.write(ACTOR, action, self.res(name), "success", reason=reason)
        return out


def _disable(acts: _Acts, users: Users, name: str) -> bool:
    uid = users.find(name)
    if uid is None or users.status(uid) == "disabled":
        return False
    acts.do("users.disable", name, lambda: users.disable(name), "user_disabled")
    return True


def _forget(roster: Path, users: Users, audit) -> int:
    acts, n = _Acts(users, audit), 0
    for _, name, disabled in users.demo_accounts():
        n += _disable(acts, users, name) if not disabled else 0
    print(f"disabled {n} demo accounts")
    try:
        print(f"roster file: {seedfile.forget(roster)}")
    except seedfile.SeedFileError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    return 0


def run(out: Path | str | None, *, reset: bool, forget: bool, data_dir: Path) -> int:
    blame = posture()
    if blame:
        print(f"refused: the demo seed needs the plain-HTTP demo posture; check {blame}", file=sys.stderr)
        return 2
    default = out is None
    roster = Path(out or ROSTER_DEFAULT)
    users, audit = Users(init(data_dir)), JsonlAudit(Path(data_dir) / "audit.jsonl", time.time)
    try:
        if forget:
            return _forget(roster, users, audit)
        return _seed(roster, default, reset, users, audit)
    except seedfile.SeedFileError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # an audit row or a database write failed: say which kind, never what was in it
        print(f"seed stopped: {type(e).__name__}; run the same command again to finish", file=sys.stderr)
        return 3


def _seed(roster: Path, default: bool, rotate: bool, users: Users, audit) -> int:
    if default:
        try:
            roster.parent.mkdir(mode=0o700, exist_ok=True)
        except OSError as e:  # the container's working directory is not writable by the app user
            raise seedfile.SeedFileError(f"cannot create {roster.parent} ({type(e).__name__}); pass --out PATH to a writable file") from None
    old = _parse(seedfile.read_text(roster)) if roster.exists() else None  # refuses a bad mode, owner or type before any user is touched
    accounts = users.demo_accounts()
    marked = {n for _, n, _ in accounts}
    if old is None and not rotate and marked:
        enabled = {n for _, n, d in accounts if not d}
        whole = all(n in enabled and (n not in TEAM_OF or (users.team_of(users.find(n)) or (0, ""))[1] == TEAM_OF[n])
                    for n, _ in ACTIVE + INVITED)  # a forgotten or half-seeded roster needs new credentials: not this path
        if whole:  # nothing to create or change: do not write credentials anywhere
            print("roster unchanged: every demo user exists, no credentials written (run seed --rotate for a new roster)")
            return 0
        print("credentials file missing: run seed --rotate", file=sys.stderr)
        return 3
    plan, secrets_by_name = {}, {}
    for name, roles in ACTIVE + INVITED:
        invited = (name, roles) in INVITED
        uid = users.find(name)
        adopt = uid is not None and name not in marked and name in ADOPT
        if uid is None:
            state = "created"
        elif name in marked and not rotate:
            state = "existing"
        elif name in marked or adopt:
            state = "rotated" if name in marked else "adopted"
        else:
            state = "existing"  # somebody else's account with a roster name: not touched, not marked
        plan[name] = state
        if state == "existing":
            if name in marked and name in (old or {}):
                secrets_by_name[name] = old[name]
        else:
            secrets_by_name[name] = ("", new_invite_code()) if invited else (generate_password(name), "")
    acts, now = _Acts(users, audit), time.time()

    def held() -> dict:  # what each account holds now: its new secret only once its change is made
        return {n: secrets_by_name.get(n, ("", "")) if plan[n] == "existing" or n in acts.done
                else (old or {}).get(n, ("", "")) if plan[n] == "rotated" else ("", "") for n in plan}
    seedfile.write_text_0600(roster, _render(users, held()))  # the file FIRST: a write that fails stops before any change
    try:
        _apply(acts, users, plan, secrets_by_name, marked, now)
        final = _render(users, secrets_by_name)
        if final != seedfile.read_text(roster):  # new secrets, and staff ids and teams of accounts that did not exist at the first write
            seedfile.write_text_0600(roster, final)
    except Exception as e:  # say which kind, never what was in it
        try:
            seedfile.write_text_0600(roster, _render(users, held()))
        except Exception as rewrite:
            print(f"seed stopped: {type(e).__name__}; the roster could not be brought up to date ({type(rewrite).__name__}): run seed --rotate", file=sys.stderr)
            return 3
        print(f"seed stopped: {type(e).__name__}; the roster holds the secrets in effect now; run the same command again to finish", file=sys.stderr)
        return 3
    counts = {s: sum(1 for v in plan.values() if v == s) for s in ("created", "existing", "rotated", "adopted")}
    for name, _ in ACTIVE + INVITED:
        print(f"{plan[name]}: {name} {users.get_any(users.find(name)).staff_id}")
    print(f"created {counts['created'] + counts['adopted']}, existing {counts['existing']}, rotated {counts['rotated']}, invited {len(INVITED)}")
    print(f"roster file: {roster}")
    return 0


def _apply(acts: _Acts, users: Users, plan: dict, secrets_by_name: dict, marked: set, now: float) -> None:
    for name, roles in ACTIVE + INVITED:
        state, (pw, code), invited = plan[name], secrets_by_name.get(name, ("", "")), (name, roles) in INVITED
        if state == "existing":
            continue
        if state == "created":
            def make():
                u = users.create_invited(name, roles[0], roles, demo=True) if invited else users.add_user(name, pw, roles[0], roles=roles, demo=True)
                if invited:
                    users.invite(u.id, now, code)
            acts.do("users.create", name, make, "user_created")
        else:
            def redo():
                uid = users.find(name)
                if invited:  # the secret first, the mark and enable last: a failure leaves the account as it was
                    users.reset_to_invited(uid)
                    users.invite(uid, now, code)
                else:
                    users.set_password(uid, pw)  # ends the account's sessions
                users.mark_demo(uid)
                users.enable(uid)
            acts.do("users.password_reset", name, redo, "password_reset")
        log.info(json.dumps({"event": "seed_user", "name": name, "state": state}))
    ours = marked | {n for n, s in plan.items() if s != "existing"}
    teams = {t: i for i, t in users.teams()}
    for i, tname in enumerate(TEAMS, 1):
        if tname not in teams:
            teams[tname] = users.create_team(tname, users.find(f"demo-sup-{i}"))
    for name, tname in TEAM_OF.items():
        uid = users.find(name)
        if uid is not None and name in ours and users.team_of(uid) is None:
            users.assign_team(uid, teams[tname])
    for name in OLD:
        _disable(acts, users, name)
