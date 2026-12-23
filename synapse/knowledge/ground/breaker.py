"""A provider's circuit breaker."""
import time

from synapse.knowledge.ground.config import BREAKER_COOLDOWN_S, BREAKER_THRESHOLD


class Breaker:
    """Opens after `threshold` consecutive failures (the provider's breaker_threshold), or at once for a 429 with Retry-After (trip). After the cooldown one probe
    goes through; a probe that never reports back (the worker cancelled it) frees the next one a cooldown later."""

    def __init__(self, clock=time.monotonic, *, threshold: int = BREAKER_THRESHOLD, cooldown_s: float = BREAKER_COOLDOWN_S):
        self.clock, self.threshold, self.cooldown_s = clock, threshold, cooldown_s
        self.failures, self.open_until, self.probe_until = 0, 0.0, 0.0

    def blocked(self) -> bool:
        return self.failures >= self.threshold and self.clock() < max(self.open_until, self.probe_until)

    def state(self) -> str:
        """closed; open (calls are skipped); half_open (the cooldown has passed: the next call is the probe)."""
        return "closed" if self.failures < self.threshold else "open" if self.blocked() else "half_open"

    def allow(self) -> bool:
        if self.blocked():
            return False
        if self.failures >= self.threshold:
            self.probe_until = self.clock() + self.cooldown_s
        return True

    def success(self) -> None:
        self.failures, self.probe_until = 0, 0.0

    def failure(self) -> None:
        self.failures, self.probe_until = self.failures + 1, 0.0
        if self.failures >= self.threshold:
            self.open_until = self.clock() + self.cooldown_s

    def neutral(self) -> None:
        """A reply that is neither a success nor a failure (a shed): the probe slot it took is free again."""
        self.probe_until = 0.0

    def trip(self, seconds: float) -> None:
        self.failures, self.probe_until, self.open_until = self.threshold, 0.0, self.clock() + seconds
