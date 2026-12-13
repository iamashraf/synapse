"""Run a coroutine on simulated time: the event loop's clock and time.time, time.perf_counter and time.monotonic (and
their _ns forms) read one simulated clock that stands still while code runs and, whenever the loop has nothing to do
but wait for its next timer, jumps to that timer instead of sleeping. Timers fire in their real order and every delay
keeps its length, but a 30 s spoken session takes about a second, and a loaded machine cannot reorder a timer against
a frame: the order no longer depends on how fast the machine is.

The clock never jumps while work runs on another thread (loop.run_in_executor, asyncio.to_thread, anyio.to_thread): the
loop waits for the thread's result for real. Only for in-process code: a socket to another process is not watched,
and code that busy-waits on the clock without yielding to a timer would never see it move."""
from __future__ import annotations

import asyncio
import contextlib
import time

import anyio.to_thread

_busy = 0
_run_sync = anyio.to_thread.run_sync
_REAL_MONOTONIC = time.monotonic
_held = 0.0  # real seconds during which some thread was counted busy
_since = 0.0


def _enter() -> None:
    global _busy, _since
    if not _busy:
        _since = _REAL_MONOTONIC()
    _busy += 1


def _leave() -> None:
    global _busy, _held
    _busy -= 1
    if not _busy:
        _held += _REAL_MONOTONIC() - _since


def held() -> float:
    """Real seconds spent with a thread counted busy, the current stretch included."""
    return _held + (_REAL_MONOTONIC() - _since if _busy else 0.0)


async def _counted_run_sync(*a, **kw):
    _enter()
    try:
        return await _run_sync(*a, **kw)
    finally:
        _leave()


anyio.to_thread.run_sync = _counted_run_sync

_REAL = {name: getattr(time, name) for name in ("time", "perf_counter", "monotonic")}
_REAL_NS = {name + "_ns": getattr(time, name + "_ns") for name in _REAL}


class VirtualClockLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__()
        self.skew = 0.0
        self.base = {name: real() for name, real in _REAL.items()}
        self.jump = True
        select = self._selector.select

        def jumping_select(timeout=None):
            if self.jump and timeout and not _busy:
                if events := select(0):
                    return events
                self.skew += timeout
                return []
            return select(timeout)
        self._selector.select = jumping_select

    def time(self):
        return self.base["monotonic"] + self.skew

    def run_in_executor(self, executor, func, *args):
        _enter()
        fut = super().run_in_executor(executor, func, *args)
        fut.add_done_callback(lambda _: _leave())
        return fut


@contextlib.contextmanager
def simulated(loop: VirtualClockLoop):
    """time.* read `loop`'s clock inside the block. Nested blocks restore the clock outside them."""
    before = {name: getattr(time, name) for name in _REAL | _REAL_NS}
    reads = 0

    def now(name: str) -> float:
        nonlocal reads
        reads += 1
        return loop.base[name] + loop.skew + reads * 1e-6
    for name in _REAL:
        setattr(time, name, lambda name=name: now(name))
        setattr(time, name + "_ns", lambda name=name: int(now(name) * 1e9))
    try:
        yield
    finally:
        for name, fn in before.items():
            setattr(time, name, fn)


def run(coro):
    """asyncio.run on simulated time."""
    with asyncio.Runner(loop_factory=VirtualClockLoop) as runner, simulated(loop := runner.get_loop()):
        try:
            return runner.run(coro)
        finally:
            loop.jump = False


def is_virtual() -> bool:
    return isinstance(asyncio.get_running_loop(), VirtualClockLoop)
