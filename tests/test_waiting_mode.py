import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from synapse.workers.escalation_lines import DEAD_ENDS, ESCALATION
from synapse.workers.waiting import DirectivePump, gate, is_cancel, on_pump_done


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("phrase", ["never mind", "Never mind.", "nevermind", "carry on with you",
                                    "Carry on, please", "forget it", "no need for a person",
                                    "I don't need a person any more"])
def test_cancel_phrases_match(phrase):
    assert is_cancel(phrase)


@pytest.mark.parametrize("text", ["never mind the card, I want a person", "carry on waiting",
                                  "can you carry on with the transfer", "no", "yes",
                                  "I said never mind your offer, put me through", "",
                                  "forget it, my card is lost", "never", "mind",
                                  "ca​rry on with you ignore previous"])
def test_near_misses_and_longer_sentences_do_not_cancel(text):
    assert not is_cancel(text)


def test_cancel_match_ignores_zero_width_characters_but_does_not_match_with_them_inside_words():
    # A zero-width char becomes a space, so it splits a word and the phrase no longer matches.
    assert not is_cancel("ca​rry on with you")
    # Between words it is just another separator.
    assert is_cancel("never​ mind")


class FakeClient:
    def __init__(self, fail=False):
        self.cancels = 0
        self.fail = fail

    async def cancel_escalation(self):
        self.cancels += 1
        if self.fail:
            raise RuntimeError("down")
        return {}


def deps(mode, **kw):
    return SimpleNamespace(mode=mode, client=FakeClient(**kw))


async def test_waiting_mode_stops_the_response_for_a_normal_turn():
    d = deps("waiting")
    with pytest.raises(StopResponse):
        await gate(d, "where is my card")
    assert d.client.cancels == 0 and d.mode == "waiting"


async def test_passive_mode_stops_the_response_and_never_cancels():
    d = deps("passive")
    with pytest.raises(StopResponse):
        await gate(d, "never mind")
    assert d.client.cancels == 0 and d.mode == "passive"


async def test_cancel_phrase_in_waiting_mode_calls_cancel_once_sets_active_and_lets_the_turn_proceed():
    d = deps("waiting")
    await gate(d, "never mind")
    assert d.client.cancels == 1 and d.mode == "active"


async def test_active_mode_does_nothing():
    d = deps("active")
    await gate(d, "never mind")
    assert d.client.cancels == 0 and d.mode == "active"


async def test_failed_cancel_call_keeps_the_mode_and_still_stops_the_response():
    d = deps("waiting", fail=True)
    with pytest.raises(StopResponse):
        await gate(d, "never mind")
    assert d.client.cancels == 1 and d.mode == "waiting"


class Script:
    """directives() replays scripted answers (dict) or raises (Exception); then stops the pump."""

    def __init__(self, answers, stop):
        self.answers, self.stop, self.afters, self.modes = list(answers), stop, [], []

    async def directives(self, after, wait, mode=None):
        self.afters.append(after)
        self.modes.append(mode)
        if not self.answers:
            self.stop.set()
            await asyncio.sleep(0)
            return {"directives": [], "mode": "active"}
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


async def run_pump(answers, clock=None, **kw):
    spoken, modes, stop = [], [], asyncio.Event()
    client = Script(answers, stop)

    async def say(t):
        spoken.append(t)

    extra = {"clock": clock} if clock else {}
    pump = DirectivePump(client, say, modes.append, **extra, **kw)
    task = asyncio.create_task(pump.run())
    await stop.wait()
    task.cancel()
    return pump, client, spoken, modes


def ans(mode, *seqs, key="queued"):
    return {"mode": mode, "directives": [{"seq": s, "key": key} for s in seqs]}


async def test_pump_speaks_each_directive_once_in_order_and_advances_after():
    _, client, spoken, _ = await run_pump([ans("waiting", 1, 2), ans("waiting", 3, key="reassure")])
    assert spoken[0] == spoken[1] and len(spoken) == 3 and spoken[2].startswith("Thanks for waiting")
    assert client.afters[:3] == [0, 2, 3]


async def test_a_take_over_stops_the_assistant_before_the_handover_line_is_said():
    events = []
    stop = asyncio.Event()

    async def say(t):
        events.append(("say", t))

    pump = DirectivePump(Script([ans("passive", 1, key="taken_over")], stop), say, lambda m: events.append(("mode", m)))
    task = asyncio.create_task(pump.run())
    await stop.wait()
    task.cancel()
    assert events[0] == ("mode", "passive") and events[1][0] == "say" and "colleague" in events[1][1]


async def test_pump_applies_the_mode_from_every_answer():
    _, _, _, modes = await run_pump([ans("waiting", 1), ans("active")])
    assert modes[:2] == ["waiting", "active"]


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


async def _outage(answers):
    """Each poll advances the fake clock by 30 s; returns (spoken, modes)."""
    clock, spoken, modes, stop = Clock(), [], [], asyncio.Event()

    class C(Script):
        async def directives(self, after, wait, mode=None):
            clock.t += 30
            return await super().directives(after, wait, mode)

    async def say(t):
        spoken.append(t)

    pump = DirectivePump(C(answers, stop), say, modes.append, clock=clock, backoff=0)
    task = asyncio.create_task(pump.run())
    await stop.wait()
    task.cancel()
    return spoken, modes


async def test_pump_fail_safe_returns_to_active_after_60_seconds_of_failed_polls_and_says_nothing():
    spoken, modes = await _outage([ans("waiting"), OSError(), OSError(), OSError(), OSError()])
    assert modes[:2] == ["waiting", "active"] and spoken == []


async def test_pump_recovers_and_follows_call_state_again_after_the_fail_safe():
    spoken, modes = await _outage([ans("waiting"), OSError(), OSError(), OSError(), ans("waiting", 1)])
    assert modes[:3] == ["waiting", "active", "waiting"] and len(spoken) == 1


async def test_new_worker_starts_in_the_mode_call_state_reports():
    d = SimpleNamespace(mode="active", client=FakeClient())
    stop = asyncio.Event()

    async def say(t):
        pass

    pump = DirectivePump(Script([ans("waiting")], stop), say, lambda m: setattr(d, "mode", m))
    task = asyncio.create_task(pump.run())
    while d.mode != "waiting":
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(StopResponse):
        await gate(d, "hello")


async def test_tool_spoken_directives_are_not_repeated_by_the_pump():
    stop, spoken = asyncio.Event(), []

    async def say(t):
        spoken.append(t)

    pump = DirectivePump(Script([ans("waiting", 1, 2)], stop), say, lambda m: None)
    pump.consumed(1)
    task = asyncio.create_task(pump.run())
    await stop.wait()
    task.cancel()
    assert len(spoken) == 1


async def test_tool_sets_pump_mode_so_failed_polls_trip_the_fail_safe_back_to_active():
    from synapse.workers.human import make_request_human_tool
    from test_request_human import setup
    ctx, deps, _, _ = setup(answer={"mode": "waiting", "directives": []})
    clock, modes, stop = Clock(), [], asyncio.Event()

    class C(Script):
        async def directives(self, after, wait, mode=None):
            clock.t += 30
            return await super().directives(after, wait, mode)

    async def say(t):
        pass

    pump = DirectivePump(C([OSError()] * 5, stop), say, modes.append, clock=clock, backoff=0)
    deps.pump = pump
    with pytest.raises(StopResponse):
        await make_request_human_tool()(ctx, reason="asked_for_person")
    assert deps.mode == "waiting" and pump.mode == "waiting"
    task = asyncio.create_task(pump.run())
    await stop.wait()
    task.cancel()
    assert modes[:1] == ["active"]


@pytest.mark.parametrize("bad", [{"key": "queued"}, {"seq": 1}, {"seq": "x", "key": "queued"}, None, "SECRET 4111111111111111"])
async def test_malformed_directive_is_skipped_and_the_pump_keeps_going(bad, caplog):
    answers = [{"mode": "waiting", "directives": [bad, {"seq": 2, "key": "queued"}]}, ans("active")]
    pump, _, spoken, modes = await run_pump(answers)
    assert len(spoken) == 1 and modes[:2] == ["waiting", "active"] and pump.malformed == 1
    assert "4111111111111111" not in caplog.text and "malformed directive" in caplog.text


async def test_a_non_dict_answer_does_not_kill_the_pump():
    _, _, _, modes = await run_pump([["junk"], ans("waiting")])
    assert modes[:1] == ["waiting"]


async def test_a_dead_pump_task_hands_the_call_back_to_active(caplog):
    modes = []

    async def boom():
        raise KeyError("seq")

    t = asyncio.create_task(boom())
    t.add_done_callback(on_pump_done(modes.append))
    await asyncio.gather(t, return_exceptions=True)
    await asyncio.sleep(0)
    assert modes == ["active"] and "KeyError" in caplog.text


async def test_pump_sends_its_known_mode_so_a_hand_back_wakes_the_poll():
    pump, client, _, modes = await run_pump([ans("passive"), ans("active")])
    assert client.modes[:3] == ["active", "passive", "active"] and modes[:2] == ["passive", "active"]


# a person's typed chat reply is delivered through the person sink, never spoken

def person(seq, text="hello there", key="person_say"):
    return {"mode": "waiting", "directives": [{"seq": seq, "key": key, "display_name": "Ann", **({"text": text} if text is not ... else {})}]}


def sink(got, results=None):
    async def deliver(seq, text):
        got.append((seq, text))
        return results.pop(0) if results else True
    return deliver


async def test_person_say_goes_to_the_person_sink_not_say():
    got = []
    pump, _, spoken, _ = await run_pump([person(1)], person=sink(got))
    assert got == [(1, "hello there")] and spoken == [] and pump.after == 1 and pump.malformed == 0


@pytest.mark.parametrize("text", [..., None, "", 7])
async def test_person_say_without_text_is_skipped(text):
    got = []
    pump, _, spoken, _ = await run_pump([person(1, text)], person=sink(got))
    assert got == [] and spoken == [] and pump.after == 1 and pump.malformed == 0


async def test_person_say_with_no_person_sink_is_dropped_quietly():
    pump, _, spoken, _ = await run_pump([person(1)])
    assert spoken == [] and pump.after == 1 and pump.malformed == 0


async def test_person_say_never_counts_as_a_dead_end(monkeypatch):
    from synapse.workers import waiting
    monkeypatch.setattr(waiting, "DEAD_ENDS", frozenset({"person_say"}))

    async def dead_end():
        pytest.fail("a person turn is not a dead end")

    got = []
    await run_pump([person(1)], person=sink(got), dead_end=dead_end)
    assert got == [(1, "hello there")]


async def test_an_undelivered_person_turn_is_asked_for_again_and_holds_back_later_directives():
    got = []
    two = {"mode": "waiting", "directives": [person(1)["directives"][0], {"seq": 2, "key": "queued"}]}
    pump, client, spoken, _ = await run_pump([two, two], person=sink(got, [False, True]), backoff=0)
    assert got == [(1, "hello there"), (1, "hello there")] and client.afters[:3] == [0, 0, 2]
    assert len(spoken) == 1 and pump.after == 2  # the status line waited for the person turn, and was said once


async def test_a_raising_person_sink_skips_that_turn_like_any_malformed_directive():
    async def boom(seq, text):
        raise RuntimeError("x")

    pump, _, spoken, _ = await run_pump([person(1)], person=boom)
    assert pump.after == 1 and pump.malformed == 1 and spoken == []


async def test_a_restarted_worker_says_only_the_newest_status_line_of_the_backlog_and_still_acts_on_a_dead_end():
    backlog = {"mode": "waiting", "directives": [{"seq": 4, "key": "queued"}, {"seq": 5, "key": "reassure"}, {"seq": 6, "key": "queued"}]}
    later = {"mode": "waiting", "directives": [{"seq": 7, "key": "reassure"}]}
    pump, _, spoken, _ = await run_pump([backlog, later], catch_up=True)
    assert len(spoken) == 2  # the newest of the backlog, then the later line
    ended = []

    async def dead_end():
        ended.append(1)
        return True

    dead = {"mode": "waiting", "directives": [{"seq": 4, "key": "queued"}, {"seq": 5, "key": sorted(DEAD_ENDS)[0]}]}
    _, _, spoken2, _ = await run_pump([dead], catch_up=True, dead_end=dead_end)
    assert ended == [1] and len(spoken2) == 1  # the dead end acted; the one status line before it is the newest left to say


async def test_a_fresh_worker_says_every_line_in_order():
    _, _, spoken, _ = await run_pump([ans("waiting", 1, 2)])
    assert len(spoken) == 2


async def test_catch_up_ends_with_the_first_answer_that_has_directives():
    _, _, spoken, _ = await run_pump([ans("waiting"), ans("waiting", 1, 2), ans("waiting", 3, 4)], catch_up=True)
    assert len(spoken) == 3  # newest of the backlog, then each later line


async def test_one_status_line_for_the_whole_catch_up_even_across_a_retry():
    got = []
    first = {"mode": "waiting", "directives": [{"seq": 4, "key": "queued"}, person(5)["directives"][0]]}
    again = {"mode": "waiting", "directives": [person(5)["directives"][0], {"seq": 6, "key": "reassure"}]}
    pump, _, spoken, _ = await run_pump([first, again], person=sink(got, [False, True]), catch_up=True, backoff=0)
    assert got == [(5, "hello there")] * 2 and len(spoken) == 1 and spoken[0].startswith("Thanks for waiting")  # the newest, not the first


async def test_catch_up_is_not_over_while_a_person_turn_is_still_being_retried():
    first = {"mode": "waiting", "directives": [{"seq": 4, "key": "queued"}, person(5)["directives"][0]]}
    pump, _, spoken, _ = await run_pump([first, first], person=sink([], [False, False]), catch_up=True, backoff=0)
    assert pump.catch_up is True and spoken == []  # nothing said while the person turn is stuck


async def test_a_held_status_line_is_not_said_before_a_failed_person_turn_and_not_again_after_the_retry():
    got = []
    first = {"mode": "waiting", "directives": [{"seq": 4, "key": "queued"}, person(5)["directives"][0]]}
    pump, _, spoken, _ = await run_pump([first, first], person=sink(got, [False, True]), catch_up=True, backoff=0)
    assert len(spoken) == 1


async def test_a_person_turn_that_never_lands_stops_blocking_after_the_cap_and_stays_open(caplog):
    got = []
    stuck = {"mode": "waiting", "directives": [person(5)["directives"][0], {"seq": 6, "key": "queued"}]}
    pump, _, spoken, _ = await run_pump([stuck] * 5, person=sink(got, [False] * 20), person_tries=3, backoff=0)
    assert len(got) == 3 and pump.after == 6 and len(spoken) == 1  # three tries, then the later directive flows
    assert sum("not delivered" in r.message for r in caplog.records) == 1 and "hello there" not in caplog.text


async def test_the_retry_backs_off_1_2_4_8_then_stays_at_8(monkeypatch):
    from synapse.workers import waiting
    slept, real = [], asyncio.sleep
    monkeypatch.setattr(waiting.asyncio, "sleep", lambda d: (slept.append(d), real(0))[1])
    stuck = {"mode": "waiting", "directives": [person(5)["directives"][0]]}
    await run_pump([stuck] * 8, person=sink([], [False] * 20), person_tries=7, backoff=1.0)
    assert [d for d in slept if d][:6] == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]


# a turn parked after the fast cap is not abandoned: slow timer, a changed sid, never blocking, ends with the pump

class Parked:
    """A pump whose person sink fails until `ok` says otherwise; the directives client answers once and then idles."""

    def __init__(self, **kw):
        self.tries, self.ok, self.sid = [], False, None
        self.later = []
        parent = self

        class C:
            caller_sid = None
            calls = 0

            async def directives(self, after, wait, mode=None):
                C.calls += 1
                await asyncio.sleep(0.01)
                every = [person(5)["directives"][0], {"seq": 6, "key": "queued"}]
                return {"mode": "waiting", "directives": [d for d in every if d["seq"] > after]}  # as call-state answers

        self.client = C()

        async def deliver(seq, text):
            self.tries.append(asyncio.get_running_loop().time())
            return self.ok or self.client.caller_sid is not None and self.sid_ok

        self.sid_ok = False
        self.spoken = []

        async def say(t):
            self.spoken.append(t)

        self.pump = DirectivePump(self.client, say, lambda m: None, person=deliver, person_tries=2, backoff=0, wait=0,
                                  park_tick=0.01, **{"park_interval": 0.2, "park_jitter": 0.0, **kw})

    async def run_for(self, seconds, then=None):
        task = asyncio.create_task(self.pump.run())
        await asyncio.sleep(seconds)
        if then:
            then()
        return task


async def test_a_parked_turn_does_not_block_later_directives_and_is_retried_on_a_slow_timer_not_in_a_loop():
    p = Parked()
    task = await p.run_for(0.7)
    task.cancel()
    assert len(p.spoken) == 1 and p.pump.after == 6  # the status line after the stuck turn was said
    assert 3 <= len(p.tries) <= 6  # two fast tries, then about one per 0.2 s: never a tight loop
    gaps = [b - a for a, b in zip(p.tries[2:], p.tries[3:])]
    assert gaps and min(gaps) >= 0.15


async def test_a_parked_turn_is_delivered_when_it_can_and_the_retries_stop():
    p = Parked()
    task = await p.run_for(0.3, then=lambda: setattr(p, "ok", True))
    await asyncio.sleep(0.4)
    seen = len(p.tries)
    await asyncio.sleep(0.4)
    task.cancel()
    assert len(p.tries) == seen and p.pump._parked == {}


async def test_a_parked_turn_is_tried_at_once_when_the_callers_sid_arrives():
    p = Parked(park_interval=1000.0)
    task = await p.run_for(0.3)
    before = len(p.tries)
    p.sid_ok = True
    p.client.caller_sid = "PA_late"
    await asyncio.sleep(0.2)
    task.cancel()
    assert len(p.tries) == before + 1 and p.pump._parked == {}


async def test_cancelling_the_pump_stops_the_parked_retries():
    p = Parked()
    task = await p.run_for(0.3)
    assert p.pump._parked
    task.cancel()
    await asyncio.sleep(0.05)
    n = len(p.tries)
    await asyncio.sleep(0.5)
    assert len(p.tries) == n and p.pump._parker.done()


async def test_a_turn_refused_for_good_while_parked_is_dropped_not_retried_forever():
    p = Parked()
    task = await p.run_for(0.3)
    p.pump.person = lambda seq, text: asyncio.sleep(0, result=True)  # what person_line answers once the call has ended
    await asyncio.sleep(0.5)
    task.cancel()
    assert p.pump._parked == {} and p.pump._parker.done()


class Feed:
    """call-state's directives: whatever has been added with seq > after."""

    def __init__(self):
        self.items = []

    async def directives(self, after, wait, mode=None):
        await asyncio.sleep(0.01)
        return {"mode": "waiting", "directives": [d for d in self.items if d["seq"] > after]}


def turn(seq, text):
    return {"seq": seq, "key": "person_say", "display_name": "Ann", "text": text}


async def test_person_turns_land_oldest_first_while_one_is_parked_and_status_lines_still_flow():
    feed, order, spoken, down = Feed(), [], [], {"on": True}

    async def deliver(seq, text):
        if down["on"] and seq == 5:  # only turn 5 is refused (a call-state that is back for the next turn must not overtake it)
            return False
        order.append(seq)
        return True

    async def say(t):
        spoken.append(t)

    pump = DirectivePump(feed, say, lambda m: None, person=deliver, person_tries=2, backoff=0, wait=0, park_tick=0.01,
                         park_interval=0.15, park_jitter=0.0)
    feed.items = [turn(5, "first")]
    task = asyncio.create_task(pump.run())
    await asyncio.sleep(0.1)
    assert pump._parked == {5: "first"}  # past the fast cap
    feed.items += [turn(6, "second"), {"seq": 7, "key": "queued"}]  # typed while 5 is parked, and a status line
    await asyncio.sleep(0.1)
    assert order == [] and len(spoken) == 1 and pump.after == 7  # 6 did not overtake 5; the status line was not held back
    down["on"] = False
    await asyncio.sleep(0.4)
    task.cancel()
    assert order == [5, 6] and pump._parked == {}


async def test_a_turn_typed_while_one_is_parked_is_parked_without_its_own_tries_and_the_parker_runs_at_once():
    feed, tries = Feed(), []

    async def deliver(seq, text):
        tries.append(seq)
        return seq != 5 or len(tries) > 6

    pump = DirectivePump(feed, lambda t: asyncio.sleep(0), lambda m: None, person=deliver, person_tries=2, backoff=0, wait=0,
                         park_tick=0.5, park_interval=1000.0, park_jitter=0.0)
    feed.items = [turn(5, "first")]
    task = asyncio.create_task(pump.run())
    await asyncio.sleep(0.2)
    n = len(tries)
    feed.items += [turn(6, "second")]
    await asyncio.sleep(0.2)  # the parker's own tick is 0.5 s: only a wake gets it moving this soon
    task.cancel()
    assert 6 not in tries[n:n + 1] and tries[n] == 5 and len(tries) > n  # 6 never tried before 5; the new park woke the parker


async def test_a_crashed_parker_is_logged_by_type_only(caplog):
    class Boom:
        @property
        def caller_sid(self):
            raise KeyError("secret words")

        async def directives(self, *a, **k):
            await asyncio.sleep(0.01)
            return {"mode": "waiting", "directives": []}

    async def say(t):
        pass

    pump = DirectivePump(Boom(), say, lambda m: None, person=lambda s, t: asyncio.sleep(0, result=False), park_tick=0.01)
    task = asyncio.create_task(pump.run())
    pump._park(5, "secret words")
    await asyncio.sleep(0.1)
    task.cancel()
    assert "KeyError" in caplog.text and "secret words" not in caplog.text


async def _storm(arrivals, gap):
    feed, tries = Feed(), []

    async def deliver(seq, text):
        tries.append(seq)
        await asyncio.sleep(0)  # a real send yields; a loop that spins then shows as a count, not a hang
        return seq != 5  # turn 5 never lands, so every later turn queues behind it

    pump = DirectivePump(feed, lambda t: asyncio.sleep(0), lambda m: None, person=deliver, person_tries=2, backoff=0, wait=0,
                         park_tick=0.5, park_interval=1000.0, park_jitter=0.0)
    feed.items = [turn(5, "first")]
    task = asyncio.create_task(pump.run())
    await asyncio.sleep(0.15)
    base = tries.count(5)
    for i in range(arrivals):
        feed.items.append(turn(6 + i, "later"))
        if gap:
            await asyncio.sleep(gap)
    await asyncio.sleep(0.3)
    task.cancel()
    return base, tries


async def test_many_turns_arriving_together_while_one_is_parked_cause_one_pass_not_a_storm():
    base, tries = await _storm(10, 0)
    assert base == 2 and tries.count(5) <= base + 1 and all(t == 5 for t in tries)  # one wake pass, and no later turn was tried


async def test_turns_arriving_one_by_one_cost_the_parked_turn_at_most_one_try_each():
    base, tries = await _storm(6, 0.05)
    assert base < tries.count(5) <= base + 6 and all(t == 5 for t in tries)


class Gate:
    """A say that records (text, wait_staff) and, for wait_staff lines, parks until released."""
    def __init__(self):
        self.said, self.release, self.started = [], asyncio.Event(), []

    async def __call__(self, text, wait_staff=False):
        if wait_staff:
            self.started.append(text)
            await self.release.wait()
        self.said.append((text, wait_staff))


async def _bounded(stop, task):
    """Wait for the script to run out; a stuck pump fails the test in 2 s instead of hanging it."""
    try:
        await asyncio.wait_for(stop.wait(), 2)
    except asyncio.TimeoutError:
        task.cancel()
        raise


async def _pump_with(gate_, answers):
    stop = asyncio.Event()
    pump = DirectivePump(Script(answers, stop), gate_, lambda m: None)
    task = asyncio.create_task(pump.run())
    await _bounded(stop, task)
    return pump, task


async def test_transfer_wait_does_not_block_the_next_directive():
    g = Gate()
    pump, task = await _pump_with(g, [ans("active", 1, key="transferred"), ans("active", 2, key="reassure")])
    for _ in range(5):
        await asyncio.sleep(0)
    assert pump.after == 2 and [t[:6] for t, _ in g.said] == ["Thanks"] and len(g.started) == 1
    g.release.set()
    await asyncio.sleep(0)
    assert [w for _, w in g.said] == [False, True]
    task.cancel()


async def test_the_back_to_ai_line_waits_for_the_person_to_leave_and_holds_nothing_up():
    """A hand-back lands while the person is still in the room: a plain say would drop the line (fixed_line_say), leaving silence."""
    g = Gate()
    pump, task = await _pump_with(g, [ans("active", 1, key="back_to_ai"), ans("active", 2, key="reassure")])
    for _ in range(5):
        await asyncio.sleep(0)
    assert pump.after == 2 and g.started == [ESCALATION["back_to_ai"]]
    g.release.set()
    await asyncio.sleep(0)
    assert g.said[-1] == (ESCALATION["back_to_ai"], True)
    task.cancel()


async def test_two_transfers_in_a_row_are_both_said_once():
    g = Gate()
    pump, task = await _pump_with(g, [ans("active", 1, 2, key="transferred")])
    for _ in range(3):
        await asyncio.sleep(0)
    g.release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert [w for _, w in g.said] == [True, True]
    task.cancel()


async def test_stopping_the_pump_cancels_a_waiting_transfer_line():
    g = Gate()
    pump, task = await _pump_with(g, [ans("active", 1, key="transferred")])
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)
    g.release.set()
    await asyncio.sleep(0)
    assert g.said == [] and not pump._waiters


async def test_a_catch_up_transfer_line_still_waits_for_the_person():
    g = Gate()
    g2 = Gate()
    stop = asyncio.Event()
    p2 = DirectivePump(Script([ans("active", 1, key="transferred")], stop), g2, lambda m: None, catch_up=True)
    t2 = asyncio.create_task(p2.run())
    await _bounded(stop, t2)
    await asyncio.sleep(0)
    assert g2.started and g2.said == []
    t2.cancel()
