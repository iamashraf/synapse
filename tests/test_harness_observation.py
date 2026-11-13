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
