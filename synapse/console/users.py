"""Staff users: scrypt-hashed passwords with a per-user salt. The cost travels inside the hash string:
scrypt$<log2 n>$<r>$<p>$<salt hex>$<hash hex>, so it can be raised later without breaking old hashes."""
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from synapse.ids import SERVICE_ACTORS, STAFF_ID

from .store import connect, next_staff_id, tx

PASSWORD_MIN, PASSWORD_MAX = 12, 256
ROLES = ("agent", "supervisor", "flow_designer", "admin", "superuser")
RANK = ROLES
INVITE_TTL = 24 * 3600
INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LOG_N, R, P = 15, 8, 1
MAXMEM = 64 * 1024 * 1024
SALT_BYTES = 16
DISTINCT_MIN = 8


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str
    staff_id: str = ""
    must_change_password: bool = False
    roles: tuple = ()

    @property
    def all_roles(self) -> tuple:
        return self.roles or (self.role,)


def fold(name: str) -> str:
    return name.strip().casefold()


def reserved_name(name: str) -> bool:
    """A login name shaped like a staff id, or equal to a service actor, would pose as another person or the system."""
    return bool(STAFF_ID.fullmatch(name)) or name in SERVICE_ACTORS


def make_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(SALT_BYTES)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**LOG_N, r=R, p=P, dklen=32, maxmem=MAXMEM)
    return f"scrypt${LOG_N}${R}${P}${salt.hex()}${h.hex()}"


def check_hash(stored: str, password: str) -> bool:
    _, log_n, r, p, salt, want = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** int(log_n), r=int(r), p=int(p),
                         dklen=32, maxmem=MAXMEM)
    return hmac.compare_digest(got, bytes.fromhex(want))


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def code_hash(code: str) -> str:
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


def password_reasons(name: str, password: str, current: str | None = None) -> list[str]:
    """Closed codes for what is wrong with a new password (the same rule as check_password_rule, plus 'same as current')."""
    out = []
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        out.append("length")
    if fold(name) in password.casefold():
        out.append("contains_username")
    if len(set(password)) < DISTINCT_MIN:
        out.append("too_few_distinct")
    if current is not None and password == current:
        out.append("same_as_current")
    return out


def new_invite_code() -> str:
    raw = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def generate_password(name: str) -> str:
    """A random one-time password that satisfies the rule."""
    while True:
        pw = secrets.token_urlsafe(18)
        if not password_reasons(name, pw):
            return pw


class LastSuperuser(Exception):
    pass


def check_password_rule(name: str, password: str) -> None:
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise ValueError(f"the password must be {PASSWORD_MIN} to {PASSWORD_MAX} characters")
    if fold(name) in password.casefold():
        raise ValueError("the password must not contain the username")
    if len(set(password)) < DISTINCT_MIN:
        raise ValueError(f"the password needs at least {DISTINCT_MIN} different characters")


class Users:
    COLS = "id, name, role, staff_id, must_change_password, roles"

    def __init__(self, path: Path):
        self.path = path
        self.compares = 0
        self._dummy = make_hash("not a real password")

    def raw(self, sql: str, args=()):
        from contextlib import closing
        with closing(connect(self.path)) as c:
            return c.execute(sql, args).fetchall()

    @staticmethod
    def _user(row) -> User:
        return User(row[0], row[1], row[2], row[3] or "", bool(row[4]), tuple(row[5].split(",")) if row[5] else (row[2],))

    @staticmethod
    def norm_roles(role: str, roles) -> tuple:
        """The role set, highest first, no duplicates; `roles` (if given) wins over `role`."""
        got = tuple(roles) if roles else ((role,) if role else ())
        if not got or any(r not in ROLES for r in got):
            raise ValueError(f"the role must be one of {', '.join(ROLES)}")
        return tuple(sorted(set(got), key=RANK.index, reverse=True))

    @staticmethod
    def _find(c, ref):
        """The id of a user given by id or by name, inside a transaction."""
        row = c.execute("SELECT id FROM users WHERE id=?" if isinstance(ref, int) else "SELECT id FROM users WHERE name=?",
                        (ref if isinstance(ref, int) else fold(ref),)).fetchone()
        return row[0] if row else None

    def _insert(self, name: str, role: str, pwhash: str, must_change: bool = False, roles=None, demo: bool = False) -> User:
        name = fold(name)
        if not name or len(name) > 64:
            raise ValueError("the name must be 1 to 64 characters")
        if reserved_name(name):
            raise ValueError("that name is reserved")
        roles = self.norm_roles(role, roles)
        role = roles[0]
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                raise ValueError("that user already exists")
            sid = next_staff_id(c, role)
            cur = c.execute("INSERT INTO users(name, role, pwhash, created_at, must_change_password, staff_id, roles, demo) VALUES(?,?,?,?,?,?,?,?)",
                            (name, role, pwhash, time.time(), int(must_change), sid, ",".join(roles), int(demo)))
            return User(cur.lastrowid, name, role, sid, must_change, roles)

    def add_user(self, name: str, password: str, role: str, must_change: bool = False, roles=None, demo: bool = False) -> User:
        check_password_rule(fold(name), password)
        self.norm_roles(role, roles)
        return self._insert(name, role, make_hash(password), must_change, roles, demo)

    def create_invited(self, name: str, role: str, roles=None, demo: bool = False) -> User:
        """A user with no password yet: status `invited` until the invite is used."""
        return self._insert(name, role, "", roles=roles, demo=demo)

    def mark_demo(self, uid: int) -> None:
        with tx(self.path) as c:
            c.execute("UPDATE users SET demo=1 WHERE id=?", (uid,))

    def demo_accounts(self) -> list[tuple[int, str, bool]]:
        """(id, name, disabled) of every demo-marked account."""
        return [(i, n, bool(d)) for i, n, d in self.raw("SELECT id, name, disabled FROM users WHERE demo=1 ORDER BY id")]

    def demo_enabled_count(self) -> int:
        return self.raw("SELECT COUNT(*) FROM users WHERE demo=1 AND disabled=0")[0][0]

    def set_roles(self, uid: int, roles) -> bool:
        """Replace the role set. The staff id never changes; `role` stays the highest of the new set."""
        roles = self.norm_roles("", roles)
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone() is None:
                return False
            c.execute("UPDATE users SET roles=?, role=? WHERE id=?", (",".join(roles), roles[0], uid))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            return True

    def invite(self, uid: int, now: float, code: str | None = None) -> tuple[str, float]:
        """A fresh code replaces any live one. Only its hash is stored; the code is returned once."""
        code, exp = code or new_invite_code(), now + INVITE_TTL
        with tx(self.path) as c:
            c.execute("INSERT OR REPLACE INTO invites VALUES(?,?,?)", (uid, code_hash(code), exp))
        return code, exp

    def invite_expiry(self, uid: int) -> float | None:
        rows = self.raw("SELECT expires_at FROM invites WHERE user_id=?", (uid,))
        return rows[0][0] if rows else None

    def activate(self, name: str, code: str, password: str, now: float, before_commit=None) -> str:
        """'ok', 'weak' (the code was right, the password is not: nothing burnt) or 'invalid' (every other failure).
        `before_commit` runs inside the transaction once the password is set: if it raises, nothing is set."""
        h = make_hash(password) if not password_reasons(name, password) else ""
        with tx(self.path) as c:
            row = c.execute("SELECT id, name, pwhash, disabled FROM users WHERE name=?", (fold(name),)).fetchone()
            inv = c.execute("SELECT code_hash, expires_at FROM invites WHERE user_id=?", (row[0],)).fetchone() if row else None
            want = inv[0] if inv else "0" * 64  # always one constant-time compare
            match = hmac.compare_digest(code_hash(code), want)
            if not (row and inv and match and not row[2] and not row[3] and now < inv[1]):
                return "invalid"
            if password_reasons(row[1], password):
                return "weak"
            c.execute("UPDATE users SET pwhash=?, must_change_password=0 WHERE id=?", (h, row[0]))
            c.execute("DELETE FROM invites WHERE user_id=?", (row[0],))
            if before_commit:
                before_commit()
            return "ok"

    def reset_to_invited(self, uid: int) -> None:
        """Remove the password (it stops working at once), end the sessions; the caller issues the invite."""
        with tx(self.path) as c:
            c.execute("UPDATE users SET pwhash='', must_change_password=0 WHERE id=?", (uid,))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))

    def status(self, uid: int) -> str | None:
        rows = self.raw("SELECT disabled, pwhash FROM users WHERE id=?", (uid,))
        return None if not rows else "disabled" if rows[0][0] else "active" if rows[0][1] else "invited"

    def set_password(self, ref, password: str, must_change: bool = False, expect: str | None = None) -> str | bool:
        """Change a password (by name or id) through the same rule and hash as add_user, and end that user's sessions.
        The new hash on success, False otherwise; with `expect`, only while the stored hash is still that one."""
        rows = self.raw("SELECT id, name FROM users WHERE id=?" if isinstance(ref, int) else "SELECT id, name FROM users WHERE name=?",
                        (ref if isinstance(ref, int) else fold(ref),))
        if not rows:
            return False
        uid = rows[0][0]
        check_password_rule(rows[0][1], password)
        h = make_hash(password)
        with tx(self.path) as c:
            if not c.execute("UPDATE users SET pwhash=?, must_change_password=? WHERE id=? AND (? IS NULL OR pwhash=?)",
                             (h, int(must_change), uid, expect, expect)).rowcount:
                return False
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            return h

    def create_team(self, name: str, supervisor_id: int | None = None) -> int:
        name = " ".join(name.split())
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM teams WHERE name=? COLLATE NOCASE", (name,)).fetchone():
                raise ValueError("that team already exists")
            return c.execute("INSERT INTO teams(name, supervisor_user_id) VALUES(?,?)", (name, supervisor_id)).lastrowid

    def teams(self) -> list[tuple[int, str]]:
        return self.raw("SELECT id, name FROM teams ORDER BY id")

    def team_of(self, uid: int) -> tuple[int, str] | None:
        rows = self.raw("SELECT t.id, t.name FROM team_members m JOIN teams t ON t.id=m.team_id WHERE m.user_id=?", (uid,))
        return tuple(rows[0]) if rows else None

    def assign_team(self, uid: int, team_id: int | None) -> bool:
        """One team per user; None removes the membership. False when the team does not exist."""
        with tx(self.path) as c:
            if team_id is None:
                c.execute("DELETE FROM team_members WHERE user_id=?", (uid,))
                return True
            if c.execute("SELECT 1 FROM teams WHERE id=?", (team_id,)).fetchone() is None:
                return False
            c.execute("INSERT OR REPLACE INTO team_members VALUES(?,?)", (uid, team_id))
            return True

    def find(self, name: str) -> int | None:
        rows = self.raw("SELECT id FROM users WHERE name=?", (fold(name),))
        return rows[0][0] if rows else None

    def verify(self, name: str, password: str) -> User | None:
        return self.check(name, password)[0]

    def check(self, name: str, password: str) -> tuple[User | None, str]:
        """verify(), plus the stored hash it compared: a later write bound to that hash fails if the password changed since."""
        rows = self.raw(f"SELECT {self.COLS}, pwhash, disabled FROM users WHERE name=?", (fold(name),))
        if rows and rows[0][6]:
            user, stored, disabled = self._user(rows[0]), rows[0][6], rows[0][7]
        else:  # unknown or invited user: do the same work against a dummy hash so timing does not show existence
            user, stored, disabled = None, self._dummy, 1
        self.compares += 1
        ok = check_hash(stored, password[:PASSWORD_MAX]) and len(password) <= PASSWORD_MAX
        return (user if ok and not disabled else None), stored

    def get(self, uid: int) -> User | None:
        rows = self.raw(f"SELECT {self.COLS} FROM users WHERE id=? AND disabled=0", (uid,))
        return self._user(rows[0]) if rows else None

    def get_any(self, uid: int) -> User | None:
        rows = self.raw(f"SELECT {self.COLS} FROM users WHERE id=?", (uid,))
        return self._user(rows[0]) if rows else None

    def get_staff(self, staff_id: str) -> User | None:
        rows = self.raw(f"SELECT {self.COLS} FROM users WHERE staff_id=?", (staff_id,))
        return self._user(rows[0]) if rows else None

    def all(self, only: int | None = None) -> list[tuple[User, str, float]]:
        """Every user with status and creation time, oldest first; `only`: just that id."""
        where, args = ("WHERE id=? ", (only,)) if only is not None else ("", ())
        return [(self._user(r), "disabled" if r[6] else "active" if r[7] else "invited", r[8])
                for r in self.raw(f"SELECT {self.COLS}, disabled, pwhash, created_at FROM users {where}ORDER BY id", args)]

    def list(self) -> list[tuple[str, str, bool]]:
        return [(n, r, bool(d)) for n, r, d in self.raw("SELECT name, role, disabled FROM users ORDER BY id")]

    def count_active(self, role: str) -> int:
        return self.raw("SELECT COUNT(*) FROM users WHERE role=? AND disabled=0", (role,))[0][0]

    def disable(self, ref) -> bool:
        with tx(self.path) as c:
            uid = self._find(c, ref)
            if uid is None:
                return False
            role, dis = c.execute("SELECT role, disabled FROM users WHERE id=?", (uid,)).fetchone()
            if role == "superuser" and not dis and c.execute(
                    "SELECT COUNT(*) FROM users WHERE role='superuser' AND disabled=0").fetchone()[0] <= 1:
                raise LastSuperuser
            c.execute("UPDATE users SET disabled=1 WHERE id=?", (uid,))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            return True

    def enable(self, ref) -> bool:
        with tx(self.path) as c:
            uid = self._find(c, ref)
            if uid is None:
                return False
            c.execute("UPDATE users SET disabled=0 WHERE id=?", (uid,))
            return True
