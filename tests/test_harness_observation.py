"""The harness itself: a confirmation that acts after an unclear reply must make a confirmation test fail."""
import asyncio

import pytest
import test_confirm

from livekit.agents import StopResponse
from synapse.workers.confirm import ConfirmedAction


@pytest.mark.parametrize("delay", [0.4, 1.5])
def test_a_confirmation_that_acts_late_after_an_unclear_reply_fails_the_suite(tmp_path, monkeypatch, delay):
    real = ConfirmedAction.on_user_turn_completed

    async def faulty(self, turn_ctx, msg):
        try:
            await real(self, turn_ctx, msg)
        except StopResponse:
            if self._asked_again and not getattr(self, "_stray", False):
                self._stray = True

                async def stray():
                    await asyncio.sleep(delay)
                    await self._confirm()
                    await self._act()
                self._stray_task = asyncio.create_task(stray())
            raise
    monkeypatch.setattr(ConfirmedAction, "on_user_turn_completed", faulty)
    with pytest.raises(AssertionError):
        test_confirm.test_an_unclear_reply_is_asked_once_more_and_nothing_is_frozen(tmp_path, "what are my fees")


def test_a_slow_call_state_thread_does_not_run_out_a_worker_timeout(tmp_path, monkeypatch):
    """Call-state's sync routes run on threads, and a loaded machine starves them. The harness clock stands still while one
    runs, as a fast service would answer, so a worker timeout never fires on load alone. The parity flake: the turn's record
    read ran past RECORD_WAIT, the hook went on without it and the cards were never fetched."""
    import time

    import virtual_clock
    from test_worker_flow_turns import freezer

    from synapse.workers import base
    h = freezer(tmp_path, "v002")
    monkeypatch.setattr(base, "RECORD_WAIT", 0.01)
    real = virtual_clock._run_sync

    def starved(func, *a, **kw):
        def late(*x):
            time.sleep(0.05)  # five times RECORD_WAIT on the real clock
            return func(*x)
        return real(late, *a, **kw)
    monkeypatch.setattr(virtual_clock, "_run_sync", starved)
    h.run("freeze my debit card")
    assert ("list_cards", "allowed") in [(r["action"], r["outcome"]) for r in h.audit() if "action" in r]
