"""Staff users: scrypt-hashed passwords with a per-user salt, stored with their parameters."""
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .store import connect, tx

PASSWORD_MIN, PASSWORD_MAX = 12, 256
ROLES = ("agent", "supervisor", "admin")
N, R, P = 2**14, 8, 1  # same cost as the bank PIN hash
SALT_BYTES = 16


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str


def fold(name: str) -> str:
    return name.strip().casefold()


def _scrypt(password: str, salt: bytes, n: int = N, r: int = R, p: int = P) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)


class Users:
    def __init__(self, path: Path):
        self.path = path
        self.compares = 0  # test hook: how many scrypt comparisons verify() has made
        salt = os.urandom(SALT_BYTES)
        self._dummy = (salt, _scrypt("not a real password", salt))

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
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            raise ValueError(f"the password must be {PASSWORD_MIN} to {PASSWORD_MAX} characters")
        salt = os.urandom(SALT_BYTES)
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                raise ValueError("that user already exists")
            cur = c.execute("INSERT INTO users(name, role, salt, hash, n, r, p, created_at) VALUES(?,?,?,?,?,?,?,?)",
                            (name, role, salt, _scrypt(password, salt), N, R, P, time.time()))
            return User(cur.lastrowid, name, role)

    def verify(self, name: str, password: str) -> User | None:
        rows = self.raw("SELECT id, name, role, salt, hash, n, r, p, disabled FROM users WHERE name=?", (fold(name),))
        if rows:
            uid, uname, role, salt, want, n, r, p, disabled = rows[0]
        else:  # unknown user: do the same work against a dummy hash so timing does not show existence
            uid = uname = role = None
            salt, want = self._dummy
            n, r, p, disabled = N, R, P, 1
        self.compares += 1
        got = _scrypt(password[:PASSWORD_MAX], salt, n, r, p)
        ok = hmac.compare_digest(got, want) and len(password) <= PASSWORD_MAX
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
