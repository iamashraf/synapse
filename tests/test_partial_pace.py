"""How many live partials one spoken line costs call-state, on simulated time: a scripted line, one word every 0.32 s
(about three words a second, the pace the synchroniser plays them at), counted at the old 0.25 s interval and at the
budgeted one."""
import asyncio

import virtual_clock

from synapse.workers import live_transcript
from synapse.workers.live_transcript import PartialPoster

WORDS = "your new card will reach you by post within the coming week".split()
LINE = " ".join(WORDS)
GAP = 0.32


class Client:
    call_id = "c1"

    def __init__(self, status=204):
        self.sent, self.status = [], status

    async def partial(self, who, seg, rev, text, held):
        self.sent.append((round(asyncio.get_running_loop().time() - self.t0, 2), seg, rev, text))
        return self.status


async def speak(p, seg, words=WORDS):
    text = ""
    for w in words:
        text += w + " "
        p.put("agent", seg, text)
        await asyncio.sleep(GAP)


def scripted(after_line, status=204):
    """Play LINE through a running poster, then `after_line(poster)`; the client with what was sent."""
    c = Client(status)

    async def go():
        loop = asyncio.get_running_loop()
        c.t0 = loop.time()
        p = PartialPoster(c, clock=loop.time)
        t = asyncio.create_task(p.run())
        await speak(p, "aaa")
        await after_line(p, t)
        t.cancel()
    virtual_clock.run(go())
    return c


async def final_then_wait(p, t):
    p.finish("agent", "aaa")
    await asyncio.sleep(5)


def test_a_line_costs_fewer_posts_and_its_first_word_still_goes_at_once(monkeypatch):
    assert live_transcript.INTERVAL == 0.5
    now = scripted(final_then_wait).sent
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.25)
    before = scripted(final_then_wait).sent
    assert (len(before), len(now)) == (11, 8)  # 0.25 s sent every word but one the mask held back
    assert [at for at, *_ in now] == [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5]
    assert [rev for _, _, rev, _ in now] == list(range(8))
    assert now[0][3] == "your" and all(LINE.startswith(text) for *_, text in now)
    assert max(len(b[3].split()) - len(a[3].split()) for a, b in zip(now, now[1:])) == 2  # the view grows by two words at most


def test_the_last_words_are_sent_when_no_final_comes():
    async def pause(p, t):
        await asyncio.sleep(5)
    sent = scripted(pause).sent
    assert sent[-1][3] == LINE and sent[-1][0] <= len(WORDS) * GAP + live_transcript.INTERVAL


def test_nothing_is_sent_after_the_final_or_after_the_task_is_cancelled():
    async def more(p, t):
        p.finish("agent", "aaa")
        n = len(p.client.sent)
        p.put("agent", "aaa", LINE + " and a late word ")
        await asyncio.sleep(5)
        assert len(p.client.sent) == n
        t.cancel()  # the hang-up: agent.py cancels its background tasks
        await speak(p, "bbb")
        assert len(p.client.sent) == n
    scripted(more)


def test_an_ended_call_takes_one_post_per_segment_and_no_more():
    async def next_line(p, t):
        await speak(p, "bbb")
    sent = scripted(next_line, status=409).sent  # 409: the call ended (or the segment has its final)
    assert [(seg, text) for _, seg, _, text in sent] == [("aaa", "your"), ("bbb", "your")]
