"""The same tool called with the same arguments REPEAT_LIMIT times in a row is a loop: before the next model request
code hands the caller to a person, once, and writes a turn.loop audit row. It never ends the call. FrontDoor through
the session harness with a scripted model; no network, no Claude."""
from fake_llm import call, say
from session_harness import harness
from livekit.agents import llm

from synapse.workers import base
from synapse.workers.base import REPEAT_LIMIT, repeated_tool


def fc(name, args="{}"):
    return llm.FunctionCall(name=name, arguments=args, call_id=f"c{id(args)}{name}")


def test_only_a_run_of_one_tool_with_the_same_arguments_counts():
    assert REPEAT_LIMIT == 4  # above call-state's MAX_VOICE_ATTEMPTS (3): verify retries never trip it
    same = [fc("verify_caller", '{"level": "voice"}') for _ in range(REPEAT_LIMIT)]
    assert repeated_tool(same) == "verify_caller"
    assert repeated_tool(same[1:]) is None  # one short
    assert repeated_tool([*same[:2], fc("verify_caller", '{ "level":"voice" }'), same[0]]) == "verify_caller"  # same JSON
    assert repeated_tool([*same[:2], fc("verify_caller", '{"level": "strong"}'), same[0]]) is None  # other arguments
    assert repeated_tool([*same[:2], fc("transfer", '{"target": "lost_card"}'), *same[:2]]) is None  # broken by another tool
    talk = llm.ChatMessage(role="user", content=["again"])
    assert repeated_tool([same[0], talk, same[0], talk, same[0], talk, same[0]]) == "verify_caller"  # across turns


def loop_call(tmp_path, monkeypatch, escalate):
    turns = [f"question {n}" for n in range(REPEAT_LIMIT + 1)]
    responses = [*(call(t, "check_verification") for t in turns), *(say("unverified", "Not yet.") for _ in turns)]
    h = harness(tmp_path, responses=responses)
    h.deps.client.escalate = escalate
    h.rows = []
    monkeypatch.setattr(base, "audit_rows", lambda call_id, agent, rows: h.rows.extend(rows))
    for t in turns:
        h.run(t)
    return h


def test_a_loop_goes_to_a_person_once_and_the_call_is_not_ended(tmp_path, monkeypatch):
    asked = []

    async def escalate(trigger, reason, attachment):
        asked.append((trigger, reason))
        return {"mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
    h = loop_call(tmp_path, monkeypatch, escalate)
    assert asked == [("ai_flag", "cannot_help")]
    assert h.rows == [("turn.loop", "error", "repeat_limit")]
    assert h.deps.mode == "waiting" and not h.deps.end_reason


def test_with_nobody_to_take_it_the_fixed_line_is_said_then_the_call_ends(tmp_path, monkeypatch):
    asked = []

    async def nobody(trigger, reason, attachment):
        asked.append(reason)
        raise RuntimeError("no route")
    h = loop_call(tmp_path, monkeypatch, nobody)
    assert asked == ["cannot_help"] and h.rows == [("turn.loop", "error", "repeat_limit"), ("turn.loop", "error", "loop")]
    assert h.deps.end_reason == "no_colleague"
    assert h.assistant_texts().count("Not yet.") == REPEAT_LIMIT - 1  # the model is not asked after the fixed line


def test_three_in_a_row_is_not_a_loop(tmp_path, monkeypatch):
    asked = []

    async def escalate(trigger, reason, attachment):
        asked.append(reason)
        return {}
    turns = [f"question {n}" for n in range(REPEAT_LIMIT - 1)]
    h = harness(tmp_path, responses=[*(call(t, "check_verification") for t in turns), *(say("unverified", "Not yet.") for _ in turns)])
    h.deps.client.escalate = escalate
    for t in turns:
        h.run(t)
    assert asked == []
