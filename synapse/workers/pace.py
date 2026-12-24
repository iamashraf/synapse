"""Turn-taking settings (SPEECH_*): parsed in one place, strict. A bad value stops the worker at start; the error names
the setting and never echoes the value."""
import asyncio
import math
import os
from dataclasses import dataclass

from livekit.agents.types import NOT_GIVEN
from livekit.agents.utils import is_given

# (env name, low, high): the defaults are Settings'
_NUM = {
    "endpoint_min": ("SPEECH_ENDPOINT_MIN", 0.2, 0.6),
    "endpoint_max": ("SPEECH_ENDPOINT_MAX", 1.5, 4.0),
    "digit_min": ("SPEECH_DIGIT_MIN", 0.8, 2.5),
    "digit_max": ("SPEECH_DIGIT_MAX", 2.0, 6.0),
    "digit_window": ("SPEECH_DIGIT_WINDOW", 5.0, 60.0),
    "filler_delay": ("SPEECH_FILLER_DELAY", 0.3, 3.0),
    "ack_delay": ("SPEECH_ACK_DELAY", 0.3, 3.0),
    "away_timeout": ("SPEECH_AWAY_TIMEOUT", 5.0, 120.0),
}
_FLAGS = {"digit_pace": "SPEECH_DIGIT_PACE", "filler_variants": "SPEECH_FILLER_VARIANTS", "knowledge_ack": "SPEECH_KNOWLEDGE_ACK"}


@dataclass(frozen=True)
class Settings:
    endpointing: str = "fixed"
    endpoint_min: float = 0.3
    endpoint_max: float = 2.5
    digit_pace: bool = False
    digit_min: float = 1.2
    digit_max: float = 4.0
    digit_window: float = 20.0
    filler_variants: bool = True
    filler_delay: float = 0.6
    knowledge_ack: bool = False  # 1: a knowledge search gets one short ack at ack_delay; 0 (default) keeps the rotating filler at filler_delay
    ack_delay: float = 0.8
    away_timeout: float = 15.0


def settings(env=None) -> Settings:
    env = os.environ if env is None else env
    out: dict = {}
    if (raw := env.get("SPEECH_ENDPOINTING")) is not None:
        if raw not in ("fixed", "dynamic"):
            raise ValueError("SPEECH_ENDPOINTING must be fixed or dynamic")
        out["endpointing"] = raw
    for key, name in _FLAGS.items():
        if (raw := env.get(name)) is not None:
            if raw not in ("0", "1"):
                raise ValueError(f"{name} must be 0 or 1")
            out[key] = raw == "1"
    for key, (name, low, high) in _NUM.items():
        if (raw := env.get(name)) is None:
            continue
        try:
            value = float(raw)
        except ValueError:
            value = math.nan
        if not low <= value <= high:
            raise ValueError(f"{name} must be a number from {low} to {high}")
        out[key] = value
    s = Settings(**out)
    if s.digit_min > s.digit_max:
        raise ValueError("SPEECH_DIGIT_MIN must not be above SPEECH_DIGIT_MAX")
    return s


DIGIT_STEPS: frozenset[str] = frozenset()  # flow step ids where the caller reads digits aloud


class DigitPace:
    """Wider endpointing while the caller reads digits. Armed by call position, never by reading text: it holds no
    transcript, only a bool and a timer. Every exit restores the base values explicitly, as update_options writes
    session-level overrides that outlive the agent. `later(seconds, fn)` makes the window timer (loop.call_later by
    default)."""

    def __init__(self, session, s: Settings, later=None):
        self._session, self._s, self._later, self._timer = session, s, later, None
        self.armed = False

    def arm(self) -> None:
        if not self._s.digit_pace:
            return
        if self._timer:
            self._timer.cancel()
        self._session.update_options(endpointing_opts={"min_delay": self._s.digit_min, "max_delay": self._s.digit_max})
        self.armed = True
        later = self._later or asyncio.get_running_loop().call_later
        self._timer = later(self._s.digit_window, self.release)

    def release(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self.armed:
            self.armed = False
            # the agent's own endpointing delay wins over the base
            try:
                a = self._session.current_agent
            except (RuntimeError, AttributeError):
                a = None
            own = {k: v for k, v in (("min_delay", getattr(a, "min_endpointing_delay", NOT_GIVEN)),
                                     ("max_delay", getattr(a, "max_endpointing_delay", NOT_GIVEN))) if is_given(v)}
            base = getattr(a, "min_delay_s", None) or self._s.endpoint_min
            self._session.update_options(endpointing_opts={"min_delay": base, "max_delay": self._s.endpoint_max, **own})

    def turn(self, digits: bool) -> None:
        """A caller turn finished: digits keep or re-arm the pace; anything else ends it."""
        self.arm() if digits else self.release()
