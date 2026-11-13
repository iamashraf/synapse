"""Login failure counters with exponential backoff, kept in SQLite so a restart does not reset them."""
import math
from pathlib import Path

from .store import tx

FREE = 3     # failures before the first wait
CAP = 900    # longest wait, and the quiet time after which a counter starts over


class Throttle:
    def __init__(self, path: Path, clock):
        self.path, self.clock = path, clock

    def retry_after(self, keys: list[str]) -> int:
        """Seconds to wait (0 if none) until every key allows a try."""
        now = self.clock()
        with tx(self.path) as c:
            rows = c.execute(f"SELECT until FROM throttle WHERE key IN ({','.join('?' * len(keys))})", keys).fetchall()
        return max([math.ceil(u - now) for (u,) in rows if u > now], default=0)

    def fail(self, keys: list[str]) -> None:
        now = self.clock()
        with tx(self.path) as c:
            for k in keys:
                row = c.execute("SELECT fails, last_fail FROM throttle WHERE key=?", (k,)).fetchone()
                fails = (row[0] if row and now - row[1] <= CAP else 0) + 1
                wait = min(CAP, 2 ** min(fails - FREE, 20)) if fails > FREE else 0
                c.execute("INSERT OR REPLACE INTO throttle VALUES(?,?,?,?)", (k, fails, now + wait, now))

    def clear(self, key: str) -> None:
        with tx(self.path) as c:
            c.execute("DELETE FROM throttle WHERE key=?", (key,))
