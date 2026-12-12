import asyncio
from types import SimpleNamespace

import pytest

from synapse.workers.review_hold import ReviewHold

pytestmark = pytest.mark.anyio


class Held(ReviewHold):
    session = SimpleNamespace(userdata=SimpleNamespace(fault=None), say=lambda *a, **k: None)


def hold(client):
    h = Held(client, "r1", 10)
    h._poll, h._reassure = 0.01, 0.0
    return h


async def test_the_poll_stops_when_the_task_is_done_and_does_not_speak():
    said = []
    h = hold(SimpleNamespace(review=lambda rid: asyncio.sleep(0, result={"state": "pending"})))
    Held.session = SimpleNamespace(userdata=SimpleNamespace(fault=None), say=lambda *a, **k: said.append(a))
    h.done = lambda: True  # another path finished the task
    await asyncio.wait_for(h._wait(), 1)
    assert said == []


async def test_on_exit_cancels_the_poll():
    h = hold(SimpleNamespace(review=lambda rid: asyncio.sleep(0, result={"state": "pending"})))
    h._watch = asyncio.create_task(h._wait())
    await asyncio.sleep(0.03)
    await h.on_exit()
    await asyncio.sleep(0)
    assert h._watch.cancelled()
