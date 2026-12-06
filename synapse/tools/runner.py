"""The wrapper every connector call goes through: one gate, then attempts inside one deadline, a retry only for a read on a
transient fault, and a typed outcome. Nothing raises, so the caller always has an outcome to audit. Reasons: tool_unavailable is a
transient fault (connect error, timeout, 502/503/504, spent deadline: what the breaker counts); tool_failed is anything else that
failed (4xx, egress refused, too large, an unexpected error); a write that failed after an attempt started is unknown."""
import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from .spec import BadShape, ToolOutcome, ToolSpec

log = logging.getLogger(__name__)
BACKOFF = 0.2  # seconds before the first retry, doubled for the next
JITTER = 0.1
OUTAGES = frozenset({"tool_breaker_open", "tool_gate_unavailable"})  # gate answers that are an outage, not a refusal


class Retryable(Exception):
    """Connect error, attempt timeout, HTTP 502/503/504."""


class Fatal(Exception):
    """4xx, any other status, egress refused, reply too large."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def run(spec: ToolSpec, *, gate: Callable[[], Awaitable[str | None]], attempt: Callable[[float], Awaitable[bytes]],
              parse: Callable[[bytes], BaseModel | str], sleep=asyncio.sleep, rand=random.random) -> ToolOutcome:
    """gate() returns None to allow, else a refusal code; it runs once per logical call, so a retry never spends the cap again."""
    try:
        reason = await gate()
    except Exception:  # call-state unreachable or broken: an outage, not a refusal
        log.warning("tool %s: gate unavailable", spec.name)
        reason = "tool_gate_unavailable"
    if reason is not None:
        return ToolOutcome(status="unavailable" if reason in OUTAGES else "refused", reason=reason, attempts=0)
    tries = spec.retries + 1 if spec.side_effect == "read" else 1  # a write never runs twice
    slot, n = spec.timeout_s / tries, 0
    try:
        async with asyncio.timeout(spec.timeout_s):
            while n < tries:
                wait = BACKOFF * 2 ** (n - 1) + rand() * JITTER if n else 0.0
                if slot - wait <= 0:  # no budget left for another attempt
                    break
                if n:
                    await sleep(wait)
                n += 1
                try:
                    async with asyncio.timeout(slot - wait):
                        body = await attempt(slot - wait)
                except (Retryable, TimeoutError):  # TimeoutError here is this attempt's own bound; the deadline arrives as cancellation
                    continue
                return ToolOutcome(status="ok", reason="tool_ok", data=parse(body), attempts=n)
    except TimeoutError:
        reason = "tool_unavailable"
    except BadShape:
        reason = "tool_bad_shape"
    except Fatal as e:
        log.warning("tool %s: fatal %s", spec.name, e.reason)  # the reason code only: never args or the body
        reason = "tool_failed"
    except Exception as e:
        log.warning("tool %s: unexpected %s", spec.name, type(e).__name__)  # fails closed, never retried; the type only, never its text
        reason = "tool_failed"
    else:
        reason = "tool_unavailable"  # every attempt hit a transient fault, or no budget was left
    if spec.side_effect == "write" and n:  # it may have run: never reported as not done
        return ToolOutcome(status="unknown", reason="outcome unknown", attempts=n)
    return ToolOutcome(status="unavailable", reason=reason, attempts=n)
