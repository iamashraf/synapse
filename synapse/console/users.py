"""Staff users: scrypt-hashed passwords with a per-user salt. The cost travels inside the hash string:
scrypt$<log2 n>$<r>$<p>$<salt hex>$<hash hex>, so it can be raised later without breaking old hashes."""
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .store import connect, tx

PASSWORD_MIN, PASSWORD_MAX = 12, 256
ROLES = ("agent", "supervisor", "admin")
LOG_N, R, P = 15, 8, 1  # n = 2**15
MAXMEM = 64 * 1024 * 1024  # OpenSSL's default 32 MiB refuses n=2**15, r=8
SALT_BYTES = 16
DISTINCT_MIN = 8


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str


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


def check_password_rule(name: str, password: str) -> None:
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise ValueError(f"the password must be {PASSWORD_MIN} to {PASSWORD_MAX} characters")
    if fold(name) in password.casefold():
        raise ValueError("the password must not contain the username")
    if len(set(password)) < DISTINCT_MIN:
        raise ValueError(f"the password needs at least {DISTINCT_MIN} different characters")


class Users:
    def __init__(self, path: Path):
        self.path = path
        self.compares = 0  # test hook: how many scrypt comparisons verify() has made
        self._dummy = make_hash("not a real password")

    def raw(self, sql: str, args=()):
        from contextlib import closing
        with closing(connect(self.path)) as c:
            return c.execute(sql, args).fetchall()

    def add_user(self, name: str, password: str, role: str) -> User:
        name = fold(name)
        if not name or len(name) > 64:
            raise ValueError("the name must be 1 to 64 characters")
        if role not in ROLES:
            raise ValueError(f"the role must be one of {', '.join(ROLES)}")
        check_password_rule(name, password)
        pwhash = make_hash(password)
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                raise ValueError("that user already exists")
            cur = c.execute("INSERT INTO users(name, role, pwhash, created_at) VALUES(?,?,?,?)",
                            (name, role, pwhash, time.time()))
            return User(cur.lastrowid, name, role)

    def set_password(self, name: str, password: str) -> bool:
        """Change a password through the same rule and hash as add_user, and end that user's sessions."""
        name = fold(name)
        check_password_rule(name, password)
        pwhash = make_hash(password)
        with tx(self.path) as c:
            row = c.execute("SELECT id FROM users WHERE name=?", (name,)).fetchone()
            if not row:
                return False
            c.execute("UPDATE users SET pwhash=? WHERE id=?", (pwhash, row[0]))
            c.execute("DELETE FROM sessions WHERE user_id=?", (row[0],))
            return True

    def find(self, name: str) -> int | None:
        rows = self.raw("SELECT id FROM users WHERE name=?", (fold(name),))
        return rows[0][0] if rows else None

    def verify(self, name: str, password: str) -> User | None:
        rows = self.raw("SELECT id, name, role, pwhash, disabled FROM users WHERE name=?", (fold(name),))
        if rows:
            uid, uname, role, stored, disabled = rows[0]
        else:  # unknown user: do the same work against a dummy hash so timing does not show existence
            uid = uname = role = None
            stored, disabled = self._dummy, 1
        self.compares += 1
        ok = check_hash(stored, password[:PASSWORD_MAX]) and len(password) <= PASSWORD_MAX
        return User(uid, uname, role) if ok and not disabled else None

    def get(self, uid: int) -> User | None:
        rows = self.raw("SELECT id, name, role FROM users WHERE id=? AND disabled=0", (uid,))
        return User(*rows[0]) if rows else None

    def list(self) -> list[tuple[str, str, bool]]:
        return [(n, r, bool(d)) for n, r, d in self.raw("SELECT name, role, disabled FROM users ORDER BY id")]

    def disable(self, name: str) -> bool:
        with tx(self.path) as c:
            row = c.execute("SELECT id FROM users WHERE name=?", (fold(name),)).fetchone()
            if not row:
                return False
            c.execute("UPDATE users SET disabled=1 WHERE id=?", (row[0],))
            c.execute("DELETE FROM sessions WHERE user_id=?", (row[0],))
            return True
