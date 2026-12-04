import asyncio
import math

import pytest

from synapse.workers import lines, pace
from synapse.workers.pace import Settings, settings

BAD = {
    "SPEECH_ENDPOINTING": ["", "Dynamic", "adaptive"],
    "SPEECH_DIGIT_PACE": ["", "true", "2"],
    "SPEECH_FILLER_VARIANTS": ["", "yes", "-1"],
    "SPEECH_ENDPOINT_MIN": ["", "abc", "0.1", "0.7", "nan", "inf"],
    "SPEECH_ENDPOINT_MAX": ["", "1.0", "4.5", "nan", "-inf"],
    "SPEECH_DIGIT_MIN": ["", "0.5", "3", "nan"],
    "SPEECH_DIGIT_MAX": ["", "1", "7", "inf"],
    "SPEECH_DIGIT_WINDOW": ["", "1", "61", "nan"],
    "SPEECH_FILLER_DELAY": ["", "0.1", "3.5", "nan", "inf"],
    "SPEECH_AWAY_TIMEOUT": ["", "4", "121", "nan", "inf"],
}


def test_unset_is_todays_behaviour():
    s = settings({})
    assert s == Settings() and s.endpointing == "fixed" and (s.endpoint_min, s.endpoint_max) == (0.3, 2.5)
    assert s.digit_pace is False and s.filler_variants is True and s.filler_delay  # variants on: no filler twice in a row == lines.FILLER_DELAY
    assert s.away_timeout == 15.0  # the library's user_away_timeout default


def test_good_values_are_read():
    s = settings({"SPEECH_ENDPOINTING": "dynamic", "SPEECH_DIGIT_PACE": "1", "SPEECH_FILLER_VARIANTS": "1",
                  "SPEECH_ENDPOINT_MIN": "0.25", "SPEECH_DIGIT_MIN": "1.5", "SPEECH_DIGIT_MAX": "5", "SPEECH_FILLER_DELAY": "1"})
    assert (s.endpointing, s.digit_pace, s.filler_variants, s.endpoint_min, s.digit_min, s.digit_max, s.filler_delay) == (
        "dynamic", True, True, 0.25, 1.5, 5.0, 1.0)


@pytest.mark.parametrize("name,bad", [(n, b) for n, vs in BAD.items() for b in vs])
def test_a_bad_value_is_refused_and_never_echoed(name, bad):
    with pytest.raises(ValueError, match=name) as e:
        settings({name: bad})
    assert not bad or bad not in str(e.value).replace(name, "")


def test_digit_min_above_max_is_refused():
    with pytest.raises(ValueError, match="SPEECH_DIGIT_MIN"):
        settings({"SPEECH_DIGIT_MIN": "2.5", "SPEECH_DIGIT_MAX": "2.0"})


def test_settings_reads_the_process_environment_by_default(monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "1.5")
    assert pace.settings().filler_delay == 1.5
    assert not math.isnan(pace.settings().filler_delay)


# --- DigitPace: a fake session and a fake timer, no clock

class _Session:
    current_agent = None  # the main agent has no endpointing of its own

    def __init__(self):
        self.calls = []

    def update_options(self, *, endpointing_opts):
        self.calls.append(endpointing_opts)


class _Timer:
    def __init__(self, fn):
        self.fn, self.cancelled = fn, False

    def cancel(self):
        self.cancelled = True


def _pace(on=True, **env):
    sess, timers = _Session(), []
    s = settings({"SPEECH_DIGIT_PACE": "1" if on else "0", **env})
    return pace.DigitPace(sess, s, later=lambda secs, fn: timers.append(_Timer(fn)) or timers[-1]), sess, timers


_BASE, _WIDE = {"min_delay": 0.3, "max_delay": 2.5}, {"min_delay": 1.2, "max_delay": 4.0}


def test_arm_widens_and_release_restores_the_base_values_explicitly():
    p, sess, _ = _pace()
    p.arm()
    p.release()
    assert sess.calls == [_WIDE, _BASE] and not p.armed


def test_the_window_timer_releases_and_a_second_release_is_a_no_op():
    p, sess, timers = _pace()
    p.arm()
    timers[0].fn()  # the window ran out
    p.release()
    assert sess.calls == [_WIDE, _BASE]


def test_arming_again_restarts_the_window_and_the_old_timer_is_cancelled():
    p, sess, timers = _pace()
    p.arm()
    p.arm()
    assert timers[0].cancelled and not timers[1].cancelled and sess.calls == [_WIDE, _WIDE]
    p.release()
    assert timers[1].cancelled and sess.calls[-1] == _BASE


def test_off_by_default_nothing_is_ever_written_to_the_session():
    p, sess, timers = _pace(on=False)
    p.arm()
    p.turn(True)
    p.release()
    assert sess.calls == [] and timers == []


def test_a_turn_with_digits_rearms_and_any_other_turn_releases():
    p, sess, _ = _pace()
    p.turn(True)
    p.turn(True)
    p.turn(False)
    assert sess.calls == [_WIDE, _WIDE, _BASE]


def test_the_pace_holds_no_text_only_a_bool_and_a_timer():
    p, *_ = _pace()
    p.turn(True)
    assert {k for k, v in vars(p).items() if isinstance(v, str)} == set()  # no string attribute that could hold caller text
    assert isinstance(p.armed, bool)


class _OwnDelay(_Session):
    """The active agent is a confirm task with its own min_delay (the library's public Agent.min_endpointing_delay)."""
    def __init__(self, min_delay=1.0):
        from livekit.agents.types import NOT_GIVEN
        super().__init__()
        self.current_agent = type("A", (), {"min_endpointing_delay": min_delay, "max_endpointing_delay": NOT_GIVEN})()


def _own(exit_path):
    sess = _OwnDelay()
    timers = []
    p = pace.DigitPace(sess, settings({"SPEECH_DIGIT_PACE": "1"}), later=lambda s, fn: timers.append(_Timer(fn)) or timers[-1])
    p.arm()
    {"handoff": p.release, "timer": lambda: timers[0].fn(), "close": p.release, "turn": lambda: p.turn(False)}[exit_path]()
    return sess.calls[-1]


@pytest.mark.parametrize("exit_path", ["handoff", "timer", "close", "turn"])
def test_release_keeps_the_active_agents_own_delay_never_a_global_base(exit_path):
    assert _own(exit_path) == {"min_delay": 1.0, "max_delay": 2.5}  # the confirm hold stays 1.0, only max falls to the base


def test_release_after_an_exception_mid_turn_still_keeps_the_own_delay():
    sess = _OwnDelay()
    p = pace.DigitPace(sess, settings({"SPEECH_DIGIT_PACE": "1"}), later=lambda *_: _Timer(None))
    p.arm()
    with pytest.raises(RuntimeError):
        try:
            raise RuntimeError("tell_verification failed")
        finally:
            p.release()
    assert sess.calls[-1]["min_delay"] == 1.0


def test_the_real_session_gets_the_wide_values_then_the_base_back():
    from livekit.agents import AgentSession

    async def go():
        sess = AgentSession()
        p = pace.DigitPace(sess, settings({"SPEECH_DIGIT_PACE": "1"}), later=lambda *_: _Timer(None))
        got = []
        for step in (p.arm, p.release):
            step()
            got.append((sess.options.endpointing["min_delay"], sess.options.endpointing["max_delay"]))
        return got
    assert asyncio.run(go()) == [(1.2, 4.0), (0.3, 2.5)]


def test_the_knowledge_agents_own_filler_follows_the_speech_settings(monkeypatch):
    from types import SimpleNamespace

    from synapse.workers import knowledge
    said = []
    stub = SimpleNamespace(session=SimpleNamespace(say=said.append, userdata=SimpleNamespace(filler_fired=0, lines=lines)), _fillers=0)
    stub._filler = lambda step=0: knowledge.KnowledgeAgent._filler(stub, step)
    stub._say_filler = lambda: knowledge.KnowledgeAgent._say_filler(stub)

    async def go(delay):
        monkeypatch.setenv("SPEECH_FILLER_DELAY", delay)
        monkeypatch.setenv("SPEECH_FILLER_VARIANTS", "1")
        t = asyncio.ensure_future(knowledge.KnowledgeAgent._filler_after_delay(stub))
        await asyncio.sleep(0.45)
        t.cancel()
    asyncio.run(go("3.0"))
    assert said == []  # the setting, not the constant 0.6 s, sets the wait
    asyncio.run(go("0.3"))
    assert said == [lines.FILLER_FIRST[0]]  # and the variants apply here too
