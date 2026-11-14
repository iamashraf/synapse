"""Staff users: scrypt-hashed passwords with a per-user salt. The cost travels inside the hash string:
scrypt$<log2 n>$<r>$<p>$<salt hex>$<hash hex>, so it can be raised later without breaking old hashes."""
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from .store import connect, next_staff_id, tx

PASSWORD_MIN, PASSWORD_MAX = 12, 256
ROLES = ("agent", "supervisor", "admin", "superuser")
INVITE_TTL = 24 * 3600
INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0 O 1 I L; 16 chars of 31 = 79 bits
LOG_N, R, P = 15, 8, 1  # n = 2**15
MAXMEM = 64 * 1024 * 1024  # OpenSSL's default 32 MiB refuses n=2**15, r=8
SALT_BYTES = 16
DISTINCT_MIN = 8


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str
    staff_id: str = ""
    must_change_password: bool = False


def fold(name: str) -> str:
    return name.strip().casefold()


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
    COLS = "id, name, role, staff_id, must_change_password"

    def __init__(self, path: Path):
        self.path = path
        self.compares = 0  # test hook: how many scrypt comparisons verify() has made
        self._dummy = make_hash("not a real password")

    def raw(self, sql: str, args=()):
        from contextlib import closing
        with closing(connect(self.path)) as c:
            return c.execute(sql, args).fetchall()

    @staticmethod
    def _user(row) -> User:
        return User(row[0], row[1], row[2], row[3] or "", bool(row[4]))

    @staticmethod
    def _find(c, ref):
        """The id of a user given by id or by name, inside a transaction."""
        row = c.execute("SELECT id FROM users WHERE id=?" if isinstance(ref, int) else "SELECT id FROM users WHERE name=?",
                        (ref if isinstance(ref, int) else fold(ref),)).fetchone()
        return row[0] if row else None

    def _insert(self, name: str, role: str, pwhash: str, must_change: bool = False) -> User:
        name = fold(name)
        if not name or len(name) > 64:
            raise ValueError("the name must be 1 to 64 characters")
        if role not in ROLES:
            raise ValueError(f"the role must be one of {', '.join(ROLES)}")
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                raise ValueError("that user already exists")
            sid = next_staff_id(c, role)
            cur = c.execute("INSERT INTO users(name, role, pwhash, created_at, must_change_password, staff_id) VALUES(?,?,?,?,?,?)",
                            (name, role, pwhash, time.time(), int(must_change), sid))
            return User(cur.lastrowid, name, role, sid, must_change)

    def add_user(self, name: str, password: str, role: str, must_change: bool = False) -> User:
        check_password_rule(fold(name), password)
        return self._insert(name, role, make_hash(password), must_change)

    def create_invited(self, name: str, role: str) -> User:
        """A user with no password yet: status `invited` until the invite is used."""
        return self._insert(name, role, "")

    def invite(self, uid: int, now: float) -> tuple[str, float]:
        """A fresh code replaces any live one. Only its hash is stored; the code is returned once."""
        raw = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(16))
        code, exp = "-".join(raw[i:i + 4] for i in range(0, 16, 4)), now + INVITE_TTL
        with tx(self.path) as c:
            c.execute("INSERT OR REPLACE INTO invites VALUES(?,?,?)", (uid, code_hash(code), exp))
        return code, exp

    def invite_expiry(self, uid: int) -> float | None:
        rows = self.raw("SELECT expires_at FROM invites WHERE user_id=?", (uid,))
        return rows[0][0] if rows else None

    def activate(self, name: str, code: str, password: str, now: float) -> str:
        """'ok', 'weak' (the code was right, the password is not: nothing burnt) or 'invalid' (every other failure)."""
        with tx(self.path) as c:
            row = c.execute("SELECT id, name, pwhash, disabled FROM users WHERE name=?", (fold(name),)).fetchone()
            inv = c.execute("SELECT code_hash, expires_at FROM invites WHERE user_id=?", (row[0],)).fetchone() if row else None
            want = inv[0] if inv else "0" * 64  # always one constant-time compare
            match = hmac.compare_digest(code_hash(code), want)
            if not (row and inv and match and not row[2] and not row[3] and now < inv[1]):
                return "invalid"
            try:
                check_password_rule(row[1], password)
            except ValueError:
                return "weak"
            c.execute("UPDATE users SET pwhash=?, must_change_password=0 WHERE id=?", (make_hash(password), row[0]))
            c.execute("DELETE FROM invites WHERE user_id=?", (row[0],))
            return "ok"

    def reset_to_invited(self, uid: int) -> None:
        """Remove the password (it stops working at once), end the sessions; the caller issues the invite."""
        with tx(self.path) as c:
            c.execute("UPDATE users SET pwhash='', must_change_password=0 WHERE id=?", (uid,))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))

    def status(self, uid: int) -> str | None:
        rows = self.raw("SELECT disabled, pwhash FROM users WHERE id=?", (uid,))
        return None if not rows else "disabled" if rows[0][0] else "active" if rows[0][1] else "invited"

    def set_password(self, ref, password: str, must_change: bool = False) -> bool:
        """Change a password (by name or id) through the same rule and hash as add_user, and end that user's sessions."""
        with tx(self.path) as c:
            uid = self._find(c, ref)
            if uid is None:
                return False
            check_password_rule(c.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone()[0], password)
            c.execute("UPDATE users SET pwhash=?, must_change_password=? WHERE id=?", (make_hash(password), int(must_change), uid))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            return True

    def find(self, name: str) -> int | None:
        rows = self.raw("SELECT id FROM users WHERE name=?", (fold(name),))
        return rows[0][0] if rows else None

    def verify(self, name: str, password: str) -> User | None:
        rows = self.raw(f"SELECT {self.COLS}, pwhash, disabled FROM users WHERE name=?", (fold(name),))
        if rows and rows[0][5]:
            user, stored, disabled = self._user(rows[0]), rows[0][5], rows[0][6]
        else:  # unknown or invited user: do the same work against a dummy hash so timing does not show existence
            user, stored, disabled = None, self._dummy, 1
        self.compares += 1
        ok = check_hash(stored, password[:PASSWORD_MAX]) and len(password) <= PASSWORD_MAX
        return user if ok and not disabled else None

    def get(self, uid: int) -> User | None:
        rows = self.raw(f"SELECT {self.COLS} FROM users WHERE id=? AND disabled=0", (uid,))
        return self._user(rows[0]) if rows else None

    def get_any(self, uid: int) -> User | None:
        rows = self.raw(f"SELECT {self.COLS} FROM users WHERE id=?", (uid,))
        return self._user(rows[0]) if rows else None

    def all(self) -> list[tuple[User, str, float]]:
        """Every user with status and creation time, oldest first."""
        return [(self._user(r), "disabled" if r[5] else "active" if r[6] else "invited", r[7])
                for r in self.raw(f"SELECT {self.COLS}, disabled, pwhash, created_at FROM users ORDER BY id")]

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
