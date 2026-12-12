"""The observers' model spend per UTC day, kept in a small file so a restart or a crash loop cannot reset it. Fail closed: a
file that exists and cannot be read or written stops every model call until a person fixes it; past the cap, the same.

Under SYNAPSE_MODEL_PROFILE=local the models run on this machine and cost nothing: the cap is not applied and no file is
read or written."""
import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from synapse.usage import price_of

log = logging.getLogger("synapse.control.spend")
SPEND_CAP = "spend_cap"
UNREADABLE = "cap_unreadable"


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class DaySpend:
    def __init__(self, path: str | None, cap_usd: float, applies: bool = True, today=_today):
        self.cap_usd, self.applies, self._today = cap_usd, applies, today
        self.path = Path(path) if path else None
        self.usd, self.day, self.broken = 0.0, today(), None
        self.held = 0.0  # estimates of the calls in flight: they count against the cap until the real cost is booked
        self._lock = asyncio.Lock()
        if applies:
            self._load()

    def _load(self) -> None:
        if self.path is None:
            self._break("OBSERVER_SPEND_FILE unset")
            return
        try:
            raw = json.loads(self.path.read_text())
            day, usd = raw["day"], float(raw["usd"])
            if not isinstance(day, str) or usd < 0 or usd != usd:
                raise ValueError
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as e:
            self._break(type(e).__name__)
            return
        if day == self.day:
            self.usd = usd

    def _break(self, why: str) -> None:
        self.broken = why
        log.error("observer spend file unusable (%s): no model calls until it is fixed: %s", why, self.path)

    def refusal(self) -> str | None:
        """None when a model call may go out now; else the coverage status that says why not."""
        if not self.applies:
            return None
        if self.broken:
            return UNREADABLE
        if self._today() != self.day:
            self.day, self.usd = self._today(), 0.0
        return SPEND_CAP if self.usd + self.held >= self.cap_usd else None

    def hold(self, model: str, input_tokens: int, max_tokens: int) -> float:
        """Sets aside the worst-case cost of one call about to go out; no await between refusal() and this keeps it atomic.
        An unpriced model holds nothing: book() then treats the cap as reached."""
        if not self.applies:
            return 0.0
        try:
            p = price_of(model)
        except KeyError:
            return 0.0
        usd = (input_tokens * p.input + max_tokens * p.output) / 1e6
        self.held += usd
        return usd

    def release(self, usd: float) -> None:
        self.held = max(0.0, self.held - usd)

    async def book(self, model: str, u) -> None:
        """Adds one model call's cost and writes the file before the next call (temp file, then an atomic rename)."""
        if not self.applies:
            return
        try:
            p = price_of(model)
            usd = (u.input_tokens * p.input + u.cache_read_tokens * p.cache_read + u.cache_creation_tokens * p.cache_write
                   + u.output_tokens * p.output) / 1e6
        except KeyError:
            usd = float("inf")
            log.error("observer model %s has no price: the day's cap is reached", model)
        async with self._lock:
            if self._today() != self.day:
                self.day, self.usd = self._today(), 0.0
            self.usd += usd
            if self.broken or self.path is None:
                return
            tmp = self.path.with_suffix(".tmp")
            try:
                with open(tmp, "w") as f:
                    f.write(json.dumps({"day": self.day, "usd": round(min(self.usd, 1e9), 6)}))
                    f.flush()
                    os.fsync(f.fileno())  # a crash after the rename must not leave an empty file: that reads as cap_unreadable
                os.replace(tmp, self.path)
            except OSError as e:
                self._break(type(e).__name__)
