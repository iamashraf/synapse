"""The runner: one gate, attempts inside one deadline, read-only retry on transient faults, a typed outcome."""
import asyncio
import time

from synapse.tools.runner import Fatal, Retryable, run
from synapse.tools.spec import BadShape, ToolSpec


def spec(**kw):
    base = dict(name="weather_now", kind="connector", title="w", side_effect="read", min_tier="unverified", data_class="public",
                timeout_s=3.0, retries=1, max_calls=5)
    return ToolSpec(**{**base, **kw})


class World:
    def __init__(self, *results, refuse=None):
        self.results, self.refuse, self.gates, self.timeouts, self.slept = list(results), refuse, 0, [], []

    async def gate(self):
        self.gates += 1
        return self.refuse

    async def attempt(self, timeout):
        self.timeouts.append(timeout)
        r = self.results.pop(0)
        if r == "hang":
            await asyncio.sleep(10)
        if isinstance(r, Exception):
            raise r
        return r

    async def sleep(self, s):
        self.slept.append(s)


def go(s, w, parse=lambda b: b.decode(), **kw):
    return asyncio.run(run(s, gate=w.gate, attempt=w.attempt, parse=parse, sleep=kw.pop("sleep", w.sleep), rand=lambda: 0.5, **kw))


def test_transient_then_ok_retries_once_and_gates_once():
    w = World(Retryable("503"), b"sunny")
    out = go(spec(), w)
    assert (out.status, out.reason, out.data, out.attempts, w.gates) == ("ok", "tool_ok", "sunny", 2, 1)
    assert w.slept == [0.25]  # 0.2 s back-off plus rand() * 0.1
    assert w.timeouts[0] == 1.5 and abs(w.timeouts[1] - 1.25) < 1e-9  # timeout_s / (retries + 1), minus that attempt's back-off


def test_back_off_doubles():
    w = World(Retryable("503"), Retryable("502"), b"ok")
    assert go(spec(retries=2), w).attempts == 3 and w.slept == [0.25, 0.45]


def test_fatal_is_not_retried(caplog):
    w = World(Fatal("http_404"), b"never")
    with caplog.at_level("WARNING", logger="synapse.tools.runner"):
        out = go(spec(), w)
    assert "http_404" in caplog.text and "weather_now" in caplog.text
    assert (out.status, out.reason, out.attempts, len(w.timeouts)) == ("unavailable", "tool_failed", 1, 1)  # not a transient fault: the breaker never counts it


def test_a_write_never_retries():  # model_construct: the validator would already zero retries on a write; this pins the runner's own check
    w = World(Retryable("503"), b"twice")
    out = go(ToolSpec.model_construct(**{**spec().model_dump(), "side_effect": "write", "retries": 1}), w)
    assert (out.status, out.reason, out.attempts, len(w.timeouts)) == ("unknown", "outcome unknown", 1, 1)  # it may have run


def test_a_write_refused_at_the_gate_is_not_unknown():
    out = go(ToolSpec.model_construct(**{**spec().model_dump(), "side_effect": "write", "retries": 0}), World(b"x", refuse="tool_cap"))
    assert (out.status, out.attempts) == ("refused", 0)


def test_retries_spent_is_unavailable():
    out = go(spec(), World(Retryable("503"), Retryable("504")))
    assert (out.status, out.reason, out.attempts) == ("unavailable", "tool_unavailable", 2)


def test_hung_attempt_is_cut_inside_the_deadline():
    w = World("hang", "hang")
    t = time.monotonic()
    out = go(spec(timeout_s=0.6), w, sleep=asyncio.sleep)
    assert time.monotonic() - t < 0.8
    assert (out.status, out.reason, out.attempts, len(w.timeouts)) == ("unavailable", "tool_unavailable", 2, 2)


def test_no_attempt_without_budget():  # 0.5 s over 2 tries leaves 0.25 s each; the 0.25 s back-off spends all of the second
    w = World(Retryable("503"), b"late")
    out = go(spec(timeout_s=0.5, retries=1), w)
    assert (out.status, out.reason, out.attempts, w.timeouts) == ("unavailable", "tool_unavailable", 1, [0.25])


def test_refused_gate_never_attempts():
    w = World(b"never", refuse="tool_cap")
    out = go(spec(), w)
    assert (out.status, out.reason, w.timeouts) == ("refused", "tool_cap", [])


def test_open_breaker_is_unavailable():
    w = World(b"never", refuse="tool_breaker_open")
    out = go(spec(), w)
    assert (out.status, out.reason, w.timeouts) == ("unavailable", "tool_breaker_open", [])


def test_bad_shape_is_not_retried():
    def parse(b):
        raise BadShape("missing")
    w = World(b"{}", b"{}")
    out = go(spec(), w, parse=parse)
    assert (out.status, out.reason, out.attempts, len(w.timeouts)) == ("unavailable", "tool_bad_shape", 1, 1)


def test_an_unexpected_error_is_unavailable_not_raised():
    out = go(spec(), World(RuntimeError("bug"), b"never"))
    assert (out.status, out.reason, out.attempts) == ("unavailable", "tool_failed", 1)


def test_a_proxy_closing_mid_handshake_is_an_outcome_not_raised():
    out = go(spec(), World(asyncio.IncompleteReadError(b"HTTP/1.1", 4), b"never"))
    assert (out.status, out.reason, out.attempts) == ("unavailable", "tool_failed", 1)


def test_a_raising_gate_is_an_outage_not_a_refusal_and_never_attempts():
    class Down(World):
        async def gate(self):
            raise OSError("call-state down")
    w = Down(b"never")
    out = go(spec(), w)
    assert (out.status, out.reason, out.attempts, w.timeouts) == ("unavailable", "tool_gate_unavailable", 0, [])


def test_ok_carries_the_typed_result():
    from tests.test_tool_spec import weather
    from synapse.tools.spec import shape
    s, _ = weather()
    out = go(s, World(b'{"current": {"temperature_2m": 3.1, "wind_speed_10m": 9, "secret": "x"}}'), parse=lambda b: shape(s, b))
    assert out.status == "ok" and out.data.model_dump() == {"temperature_c": 3.1, "wind_kmh": 9}
