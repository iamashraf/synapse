"""A model call that is slow or fails: the caller hears a fixed line, and a run of failures ends the call with a fixed
closing line, never silence and a hang-up. No network, no Claude."""
import asyncio

import pytest
from fake_llm import FakeLLM, FakeLLMStream, say
from session_harness import harness

from livekit.agents import APIConnectOptions
from livekit.agents._exceptions import APIConnectionError, APIStatusError
from synapse.workers import base, lines
from synapse.workers.agent import LLM_CONN

DEADLINE, COLD = base.FIRST_TOKEN_DEADLINE, base.HANDOFF_FIRST_TOKEN_DEADLINE  # read at import, before the fixture shortens them


class ScriptedStream(FakeLLMStream):
    def __init__(self, *a, step, **kw):
        super().__init__(*a, **kw)
        self.step = step

    async def _run(self):
        if isinstance(self.step, Exception):
            raise self.step
        if self.step == "fail":
            raise APIConnectionError("down")
        if self.step == "400":
            raise APIStatusError("bad", status_code=400, body={"error": {
                "type": "invalid_request_error", "message": "messages: the card is 4111 1111 1111 1111, pin 4821"}})
        if self.step == "slow fail":
            await asyncio.sleep(0.5)
            raise APIConnectionError("down")
        if isinstance(self.step, int | float):
            await asyncio.sleep(self.step)
        await super()._run()


class ScriptedLLM(FakeLLM):
    """One step per model call: "ok", "fail" or "slow fail" (an error before any token), or a number (seconds to
    wait, then answer)."""

    def __init__(self, steps):
        super().__init__([say("hi", "Here you go.")] * 10)
        self.steps = list(steps)

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kw):
        self.requests.append(chat_ctx.copy())
        return ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options,
                              step=self.steps.pop(0) if self.steps else "ok")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.2)
    monkeypatch.setattr(base, "HANDOFF_FIRST_TOKEN_DEADLINE", 0.2)


def scripted(tmp_path, steps):
    h = harness(tmp_path, llm=ScriptedLLM(steps))
    h.session.conn_options.llm_conn_options = APIConnectOptions(max_retry=0, timeout=5.0)
    h.closed = []
    h.session.on("close", h.closed.append)
    return h


def spoken(h):
    """What the caller heard, one string per spoken reply, lines of ours included."""
    return h.assistant_texts()


def test_the_connect_settings_and_the_deadline_fit_the_reply_budget():
    worst = (LLM_CONN.max_retry + 1) * LLM_CONN.timeout + LLM_CONN._interval_for_retry(0)
    assert LLM_CONN.max_retry == 1 and LLM_CONN.timeout == 8.0 and worst < 16.5
    # the caller is told before the first attempt gives up: never within 0.5 s of it
    assert LLM_CONN.timeout - DEADLINE >= 0.5
    assert DEADLINE == 4.5 and DEADLINE > 1.5


def test_no_first_token_in_time_says_the_line_once_and_the_answer_follows(tmp_path):
    h = scripted(tmp_path, [0.6])
    h.run("hi")
    assert spoken(h)[-1] == lines.MODEL_TROUBLE + " Here you go."
    assert h.deps.failures.take()["llm_deadline"] == 1 and h.deps.failures.streak == 0
    assert not h.closed


def test_a_slow_first_call_is_not_told_but_the_next_slow_call_is(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "HANDOFF_FIRST_TOKEN_DEADLINE", 1.0)
    h = scripted(tmp_path, [0.6, 0.6])
    assert h.session.current_agent._cold_prompt
    h.run("hi")
    assert lines.MODEL_TROUBLE not in spoken(h)[-1] and h.deps.failures.take()["llm_deadline"] == 0
    h.run("hi")
    assert spoken(h)[-1] == lines.MODEL_TROUBLE + " Here you go." and h.deps.failures.take()["llm_deadline"] == 1


def test_the_first_call_is_still_told_past_its_own_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "HANDOFF_FIRST_TOKEN_DEADLINE", 0.3)
    h = scripted(tmp_path, [0.6])
    h.run("hi")
    assert spoken(h)[-1] == lines.MODEL_TROUBLE + " Here you go." and h.deps.failures.take()["llm_deadline"] == 1


def test_the_deadlines_stay_under_the_attempt_timeout():
    assert COLD == 6.0 and DEADLINE < COLD < LLM_CONN.timeout  # fix/r3-workers: a deadline must be below the attempt timeout, or the line is never due


def test_a_fast_answer_says_nothing_extra(tmp_path):
    h = scripted(tmp_path, ["ok"])
    h.run("hi")
    assert lines.MODEL_TROUBLE not in spoken(h) and h.deps.failures.take()["llm_deadline"] == 0


def test_a_failed_call_says_the_line_once_and_the_next_turn_works(tmp_path):
    h = scripted(tmp_path, ["fail", "ok"])
    h.run("hi")
    assert spoken(h).count(lines.MODEL_TROUBLE) == 1 and not h.closed and h.deps.failures.streak == 1
    h.run("hi")
    assert "Here you go." in spoken(h) and h.deps.failures.streak == 0 and not h.closed


def test_a_call_that_is_slow_then_fails_says_the_line_only_once(tmp_path):
    h = scripted(tmp_path, ["slow fail"])
    h.run("hi")
    assert "".join(spoken(h)).count(lines.MODEL_TROUBLE) == 1


def test_failures_in_a_row_hand_the_call_to_a_person_after_a_fixed_line_and_never_end_it(tmp_path):
    """A model fault never ends the call. The limit's reply is the handoff line, the caller is queued for a
    person (ai_flag, cannot_help), and the model is never asked again: a later turn gets no reply and no request."""
    limit = 3
    h = scripted(tmp_path, ["fail"] * limit)
    asked = []

    async def escalate(trigger, reason, attachment=None):
        asked.append((trigger, reason))
        return {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
    h.deps.client.escalate = escalate
    from synapse.workers.human import StaffOnCall
    h.deps.staff = StaffOnCall()
    assert h.session.conn_options.max_unrecoverable_errors == limit
    for _ in range(limit):
        h.run("hi")
    texts = spoken(h)
    assert lines.FAULT_HANDOFF in texts and texts.count(lines.MODEL_TROUBLE) == limit - 1
    h.settle()
    assert h.closed == [] and h.deps.end_reason == "" and asked == [("ai_flag", "cannot_help")]
    requests = len(h.llm.requests)
    h.run("hello?")
    assert spoken(h)[-1] == lines.escalation_line("queued") and h.closed == [] and len(h.llm.requests) == requests


def test_failures_while_the_job_starts_never_say_no_team_when_a_person_is_then_queued(tmp_path):
    """The limit is reached while the job still starts (deps.fault_hold, no staff yet): the reply carries no fault line;
    once staff and the pump exist (release_faults) the caller hears the line that matches: a person is being asked."""
    from synapse.workers.human import StaffOnCall, release_faults
    limit = 3
    h = scripted(tmp_path, ["fail"] * limit)
    asked = []

    async def escalate(trigger, reason, attachment=None):
        asked.append((trigger, reason))
        return {"eid": "e1", "mode": "waiting", "directives": []}
    h.deps.client.escalate = escalate
    h.deps.fault_hold = True
    for _ in range(limit):
        h.run("hi")
    assert h.deps.fault is not None and lines.FAULT_NO_TEAM not in spoken(h) and asked == []
    h.deps.staff = StaffOnCall()  # the humans flag: agent.py sets staff, then releases

    async def release():
        release_faults(h.deps, h.session)
        await asyncio.sleep(0.2)
    h.runner.run(release())
    assert lines.FAULT_HANDOFF in spoken(h) and lines.FAULT_NO_TEAM not in spoken(h) and asked == [("ai_flag", "cannot_help")]


def test_the_call_stays_open_before_the_limit_with_one_fixed_line_per_failure(tmp_path):
    limit = 3
    h = scripted(tmp_path, ["fail"] * (limit - 1))
    for n in range(1, limit):
        h.run("hi")
        h.settle()
        assert spoken(h).count(lines.MODEL_TROUBLE) == n and lines.MODEL_CLOSING not in spoken(h) and not h.closed


def test_a_success_between_failures_resets_the_run(tmp_path):
    h = scripted(tmp_path, ["fail", "fail", "ok", "fail", "fail"])
    for _ in range(5):
        h.run("hi")
    h.settle()
    assert lines.MODEL_CLOSING not in spoken(h) and not h.closed


def test_a_provider_rejection_logs_the_status_and_never_the_message(tmp_path, caplog):
    h = scripted(tmp_path, ["400"])
    with caplog.at_level("WARNING", logger=base.log.name):
        h.run("hi")
    line = next(r.getMessage() for r in caplog.records if "failed before any token" in r.getMessage())
    assert "status=400" in line and "msg=" not in line and "messages:" not in line and "4111" not in line and "4821" not in line


def test_a_failure_without_a_body_logs_none_not_a_crash(tmp_path, caplog):
    h = scripted(tmp_path, ["fail"])
    with caplog.at_level("WARNING", logger=base.log.name):
        h.run("hi")
    assert any("status=None" in r.getMessage() for r in caplog.records)


def test_no_configured_voice_attempt_timeout_cuts_under_the_deadline():
    """A fallback list's attempt timeout is the voice entry's timeout_s, else 5 s (providers/factory.py): any set value
    keeps 0.5 s after the first-token deadline, so the caller is still told first. None is set in deploy/providers.toml today."""
    from synapse.providers.config import load_config
    from synapse.providers.roles import role_def
    cfg = load_config(env={})
    voice = {k: b for k, b in cfg.roles.items() if k == "voice" or k.startswith("voice.")}
    entries = {cfg.default} | {n for b in voice.values() for n in ([b.provider] if b.provider else []) + b.fallback}
    set_ = [b.timeout_s for b in voice.values()] + [cfg.providers[n].timeout_s for n in entries] + [role_def("voice").timeout_s]
    assert all(t is None or t >= DEADLINE + 0.5 for t in set_), set_


def _at_escalate(tmp_path, effects_done):
    from types import SimpleNamespace
    from synapse.workers.flow_engine import FlowRefused
    h = scripted(tmp_path, [FlowRefused("not_an_agent_step")])  # GraphLLM refuses a model at an escalate step
    h.deps.engine = SimpleNamespace(view=SimpleNamespace(type="escalate", effects_done=effects_done, flow="orders"),
                                    turn_completed=lambda text: False)
    return h


def test_the_turn_that_enters_an_escalate_step_asks_no_model_and_says_no_trouble_line(tmp_path):
    """Chat 152ba17e: the caller's yes moved the flow to its escalate step while the turn's reply started. The model was
    refused there (FlowRefused) and the caller read MODEL_TROUBLE under the person banner. The step's realiser speaks."""
    h = _at_escalate(tmp_path, effects_done=False)
    h.run("Yes please, connect me to a person.")
    assert h.llm.requests == [] and lines.MODEL_TROUBLE not in " ".join(spoken(h))
    assert h.deps.failures.streak == 0 and not h.closed


def test_a_turn_on_an_escalate_step_whose_escalation_is_over_is_never_silent(tmp_path):
    """A cancelled escalation can leave the position on the step: the caller hears the line and the streak counts, so a
    run of them still reaches a person."""
    h = _at_escalate(tmp_path, effects_done=True)
    h.run("Actually, never mind.")
    assert spoken(h).count(lines.MODEL_TROUBLE) == 1 and h.deps.failures.streak == 1
