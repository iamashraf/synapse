"""Turn-taking settings (SPEECH_*): parsed in one place, strict, and unset means today's behaviour. A bad value stops
the worker at start; the error names the setting and never echoes the value."""
import asyncio
import math
import os
from dataclasses import dataclass

from livekit.agents.types import NOT_GIVEN
from livekit.agents.utils import is_given

# (env name, default, low, high). Defaults are today's values: tests pin them against turn_handling() and lines.py.
_NUM = {
    "endpoint_min": ("SPEECH_ENDPOINT_MIN", 0.3, 0.2, 0.6),
    "endpoint_max": ("SPEECH_ENDPOINT_MAX", 2.5, 1.5, 4.0),
    "digit_min": ("SPEECH_DIGIT_MIN", 1.2, 0.8, 2.5),
    "digit_max": ("SPEECH_DIGIT_MAX", 4.0, 2.0, 6.0),
    "digit_window": ("SPEECH_DIGIT_WINDOW", 20.0, 5.0, 60.0),
    "filler_delay": ("SPEECH_FILLER_DELAY", 0.6, 0.3, 3.0),
    "away_timeout": ("SPEECH_AWAY_TIMEOUT", 15.0, 5.0, 120.0),  # the library's user_away_timeout: silence before "Are you still there?"
}
_FLAGS = {"digit_pace": "SPEECH_DIGIT_PACE", "filler_variants": "SPEECH_FILLER_VARIANTS"}


@dataclass(frozen=True)
class Settings:
    endpointing: str = "fixed"  # "dynamic" is an opt-in A/B flag: the library adapts min_delay to the caller's own pauses
    endpoint_min: float = 0.3
    endpoint_max: float = 2.5
    digit_pace: bool = False
    digit_min: float = 1.2
    digit_max: float = 4.0
    digit_window: float = 20.0
    filler_variants: bool = True  # the first waiting line rotates per call, so no line is heard twice in a row; 0 keeps FILLER[0]
    filler_delay: float = 0.6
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
    for key, (name, _default, low, high) in _NUM.items():
        if (raw := env.get(name)) is None:
            continue
        try:
            value = float(raw)
        except ValueError:
            value = math.nan
        if not low <= value <= high:  # nan fails this; inf is outside every range
            raise ValueError(f"{name} must be a number from {low} to {high}")
        out[key] = value
    s = Settings(**out)
    if s.digit_min > s.digit_max:
        raise ValueError("SPEECH_DIGIT_MIN must not be above SPEECH_DIGIT_MAX")
    return s


DIGIT_STEPS: frozenset[str] = frozenset()  # flow step ids where the caller reads digits aloud; the voice-auth step registers here


class DigitPace:
    """Wider endpointing while the caller reads digits (a reader pauses between groups). Armed by call position, never by
    reading text: it holds no transcript, only a bool and a timer. Every exit restores the base values explicitly, as
    update_options writes session-level overrides that outlive the agent. `later(seconds, fn)` makes the window timer
    (loop.call_later by default); tests pass their own."""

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
            # update_options writes into the ACTIVE activity's recogniser, so the base must not overwrite what that agent
            # set for itself (the confirm hold's 1.0 s): the agent's own delay wins, as in the library's merge
            try:
                a = self._session.current_agent
            except (RuntimeError, AttributeError):  # no agent running (the call is closing), or a bare session: the base alone
                a = None
            own = {k: v for k, v in (("min_delay", getattr(a, "min_endpointing_delay", NOT_GIVEN)),
                                     ("max_delay", getattr(a, "max_endpointing_delay", NOT_GIVEN))) if is_given(v)}
            self._session.update_options(endpointing_opts={"min_delay": self._s.endpoint_min, "max_delay": self._s.endpoint_max, **own})

    def turn(self, digits: bool) -> None:
        """A caller turn finished: digits (masked, not flagged) keep or re-arm the pace for the next group; anything else ends it."""
        self.arm() if digits else self.release()
