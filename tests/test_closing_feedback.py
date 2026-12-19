"""Goodbye before ending: the caller says they are done, the model calls end_call, code asks once for feedback; the next
end_call (an answer or a refusal) or a silence says the goodbye and ends the call. A new request instead carries on.
On by default; SYNAPSE_CLOSING_FEEDBACK=0 turns it off (set to 1 here, so a developer's environment cannot switch it off)."""
import asyncio

import pytest
from fake_llm import call, calls, say
from session_harness import fake_job_ctx, harness, lost_card_harness, run_shutdown
from test_idle_caller import idle, said, watched
from test_knowledge_agents import ISA, ISA_P, _caplog, kharness, placement, say_then_call, tool_out, user_texts  # noqa: F401 (placement, _caplog: fixtures)

from livekit.agents import AgentTask
from synapse.studio.load_agent import load_agent
from synapse.workers import agent, lines
from synapse.workers.closing import REFUSED, is_feedback
from seed_agents import FrontDoor
from synapse.workers.human import StaffOnCall
from synapse.workers.knowledge import FEEDBACK_ANSWER
from session_harness import LostCard

DONE = "No, that's everything, thanks"


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv("SYNAPSE_CLOSING_FEEDBACK", "1")


def test_on_by_default(monkeypatch):
    monkeypatch.delenv("SYNAPSE_CLOSING_FEEDBACK")
    assert all("end_call" in {t.id for t in a().tools} for a in (FrontDoor, LostCard, load_agent("general_help")))


def test_switched_off_no_agent_holds_the_tool(monkeypatch):
    monkeypatch.setenv("SYNAPSE_CLOSING_FEEDBACK", "0")
    assert not any("end_call" in {t.id for t in a().tools} for a in (FrontDoor, LostCard, load_agent("general_help")))


def settle(h):
    """A second on the harness clock: the goodbye drains and the session closes."""
    idle(h, 1)


def test_done_asks_once_for_feedback_and_keeps_the_call(tmp_path):
    h = watched(harness(tmp_path, responses=[call(DONE, "end_call")]))
    h.run(DONE)
    assert said(h)[-1] == lines.FEEDBACK_ASK and lines.GOODBYE not in said(h) and not h.closed


@pytest.mark.parametrize("answer", ["It was really helpful", "No thanks"])
def test_the_answer_gets_the_goodbye_in_full_and_the_call_ends(tmp_path, answer):
    h = watched(harness(tmp_path, responses=[call(DONE, "end_call"), call(answer, "end_call")]))
    h.run(DONE)
    h.run(answer)
    settle(h)
    assert said(h)[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and said(h).count(lines.FEEDBACK_ASK) == 1
    assert h.said(lines.GOODBYE).allow_interruptions is False
    assert h.closed and h.deps.closing == "done"


def test_the_models_own_goodbye_at_end_call_is_not_heard_only_the_fixed_lines(tmp_path):
    """The model often signs off before end_call; the caller hears code's feedback question and goodbye, not a second one."""
    answer = "It was really helpful"
    h = watched(harness(tmp_path, responses=[say_then_call(DONE, "Have a great day.", "end_call"),
                                             say_then_call(answer, "Thanks for the feedback, goodbye.", "end_call")]))
    h.run(DONE)
    h.run(answer)
    settle(h)
    heard = h.assistant_texts()
    assert heard[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and not any("great day" in t or "feedback," in t for t in heard)
    assert h.closed


def test_two_calls_in_one_turn_ask_and_do_not_say_goodbye(tmp_path):
    h = watched(harness(tmp_path, responses=[calls(DONE, ("end_call", {}), ("end_call", {}))]))
    h.run(DONE)
    settle(h)
    assert said(h)[-1] == lines.FEEDBACK_ASK and lines.GOODBYE not in said(h) and not h.closed


def test_not_while_the_caller_is_asked_to_confirm(tmp_path):
    h = watched(lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1"),
                                                       call(DONE, "end_call")]))
    h.run("freeze my debit card")
    assert isinstance(h.session.current_agent, AgentTask)
    h.run(DONE)
    assert lines.FEEDBACK_ASK not in said(h) and lines.GOODBYE not in said(h) and not h.closed


def test_silence_after_the_ask_gets_the_goodbye_not_are_you_still_there(tmp_path):
    h = watched(harness(tmp_path, responses=[call(DONE, "end_call")]))
    h.run(DONE)
    idle(h)
    assert said(h)[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and lines.STILL_THERE not in said(h) and h.closed


def test_a_new_request_instead_carries_on_and_the_ask_is_not_repeated(tmp_path):
    h = watched(harness(tmp_path, responses=[call(DONE, "end_call"), say("Actually, what time do you open?", "We open at nine."),
                                             call("Great, bye", "end_call")]))
    h.run(DONE)
    h.run("Actually, what time do you open?")
    assert said(h)[-1] == lines.FEEDBACK_ASK and not h.closed and h.deps.closing == "answered"
    idle(h)
    assert said(h)[-1] == lines.STILL_THERE and not h.closed
    h.run("Great, bye")
    settle(h)
    assert said(h).count(lines.FEEDBACK_ASK) == 1 and said(h)[-1] == lines.GOODBYE and h.closed


@pytest.mark.parametrize("state", ["chat", "pin", "staff", "waiting", "passive"])
def test_never_while_a_person_is_involved_the_keypad_is_open_or_on_a_chat(tmp_path, state):
    h = watched(harness(tmp_path, responses=[call(DONE, "end_call")], channel="chat" if state == "chat" else "voice"))
    if state == "pin":
        h.deps.expecting = "pin"
    elif state == "staff":
        h.deps.staff = StaffOnCall()
        h.deps.staff.joined("agent-human-ann")
    elif state in ("waiting", "passive"):
        h.deps.mode = state
    h.run(DONE)
    assert lines.FEEDBACK_ASK not in said(h) and lines.GOODBYE not in said(h) and not h.closed and h.deps.closing == ""
    if state in ("chat", "pin", "staff"):
        assert h.tool_outputs() == [REFUSED]


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_a_flow_call_offers_the_tool_and_ends_the_same_way(tmp_path, monkeypatch, engine):
    monkeypatch.setenv("FLOW_ENGINE", engine)
    h = watched(harness(tmp_path, engine=True, responses=[call(DONE, "end_call"), call("No thanks", "end_call")]))
    h.run(DONE)
    h.run("No thanks")
    settle(h)
    assert "end_call" in h.fake.tools[-1]
    assert said(h)[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and h.closed



def test_on_a_knowledge_agent_thanks_bye_asks_for_feedback_from_code(tmp_path, placement):
    h = watched(kharness(tmp_path))
    h.run("No, that's everything, thanks")
    assert said(h)[-1] == lines.FEEDBACK_ASK and h.llm.requests == [] and h.knowledge.calls == [] and not h.closed


def test_on_a_knowledge_agent_a_plain_thanks_is_still_the_ack_line(tmp_path, placement):
    h = watched(kharness(tmp_path))
    h.run("thanks")
    assert said(h)[-1] == lines.ACK_LINE and h.deps.closing == ""


def test_on_a_knowledge_agent_the_feedback_answer_reaches_the_model_and_the_call_ends(tmp_path, placement):
    answer = "It was really helpful, thank you"
    h = watched(kharness(tmp_path, responses=[call(answer, "end_call")]))
    h.run("thanks, bye")
    h.run(answer)
    settle(h)
    assert said(h)[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and h.knowledge.calls == [] and h.closed
    assert lines.knowledge_refusal() not in said(h)


FEEDBACK = ["It was quick and really helpful.", "it was helpful", "Yes very helpful, thanks", "Yes, very helpful. Thank you.",
            "No it was not.", "No, it wasn't helpful at all", "Good, thank you", "No thanks", "no"]


@pytest.mark.parametrize("answer", FEEDBACK)
def test_on_a_knowledge_agent_plain_feedback_says_goodbye_from_code_whatever_the_model_would_do(tmp_path, placement, answer):
    """Plain feedback such as "It was quick and really helpful." never reaches the model, so no search and no repeated answer."""
    h = watched(kharness(tmp_path, start=load_agent("general_help"), active="general_help", knowledge={"opening hours": ISA},
                         responses=[call(answer, "search_knowledge", query="opening hours"), say(tool_out(ISA_P), "Nine to one [1].")]))
    h.run("thanks, bye")
    h.run(answer)
    settle(h)
    assert h.assistant_texts()[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and h.closed and h.deps.closing == "done"
    assert h.llm.requests == [] and h.knowledge.calls == []
    assert h.said(lines.GOODBYE).allow_interruptions is False


@pytest.mark.parametrize("words", ["What time do you open?", "No, my card is gone", "Yes, I have one more thing", "No, what about loans",
                                   "Is it good?", "it was not what I asked for", "thanks, and my balance", ""])
def test_words_that_may_be_a_request_are_not_plain_feedback(words):
    assert not is_feedback(words)


def test_on_a_knowledge_agent_other_feedback_tells_the_model_it_answers_the_ask(tmp_path, placement):
    answer = "The lady who helped me was lovely"
    h = watched(kharness(tmp_path, responses=[call(answer, "end_call")]))
    h.run("thanks, bye")
    h.run(answer)
    settle(h)
    assert FEEDBACK_ANSWER in user_texts(h.llm.requests[-1]) and h.closed


def test_on_a_knowledge_agent_a_new_question_after_the_ask_is_searched_and_cited(tmp_path, placement):
    q = "What is the ISA rate please"
    h = watched(kharness(tmp_path, knowledge={"isa rate": ISA},
                         responses=[call(q, "search_knowledge", query="isa rate"), say(tool_out(ISA_P), "The Cash ISA pays 3.10% AER [1].")]))
    h.run("thanks, bye")
    h.run(q)
    assert h.assistant_texts()[-1].startswith("The Cash ISA pays 3.10% AER.") and not h.closed and h.deps.closing == "answered"


GOODBYES = ["That is all thanks.", "That is all, thank you", "No, that is everything, thank you. Goodbye.",
            "Okay, I'm all sorted now, cheers", "Nothing else, I'm done for today", "Brilliant, you've been very helpful, take care"]


@pytest.mark.parametrize("words", GOODBYES)
def test_on_a_knowledge_agent_a_goodbye_the_documents_cannot_answer_reaches_the_model(tmp_path, placement, words):
    h = watched(kharness(tmp_path, responses=[call(words, "end_call")]))
    h.run(words)
    assert h.assistant_texts()[-1] == lines.FEEDBACK_ASK and lines.knowledge_refusal() not in " ".join(h.assistant_texts()) and not h.closed
    assert len(h.llm.requests) == 1 and h.knowledge.calls
    assert "No passages found for that query." in [i.text_content for i in h.llm.requests[0].items if i.type == "message"]


def test_on_a_knowledge_agent_a_question_the_documents_cannot_answer_still_gets_the_refusal(tmp_path, placement):
    q = "who won the football last night"
    h = watched(kharness(tmp_path, responses=[say(q, "Arsenal won two nil.")]))
    h.run(q)
    assert h.assistant_texts()[-1] == lines.knowledge_refusal() + " " + lines.HUMAN_OFFER and "Arsenal" not in " ".join(h.assistant_texts())
    assert h.knowledge_log()[-1]["status"] == "refused_in_code" and h.deps.closing == ""


def test_on_a_knowledge_agent_thanks_and_a_new_question_is_answered_not_closed(tmp_path, placement):
    q = "thanks, and what about the ISA rate?"
    h = watched(kharness(tmp_path, knowledge={q: ISA}, responses=[say(q, "The Cash ISA pays 3.10% AER [1].")]))
    h.run(q)
    assert h.assistant_texts()[-1].startswith("The Cash ISA pays 3.10% AER.") and h.deps.closing == "" and not h.closed


def test_on_a_knowledge_agent_a_chat_keeps_the_refusal_in_code(tmp_path, placement):
    q = "That is all, thank you"
    h = kharness(tmp_path, channel="chat")
    h.run(q)
    assert h.llm.requests == [] and h.knowledge_log()[-1]["status"] == "refused_in_code"


@pytest.mark.parametrize("reply", ["Glad to hear it.", "Thanks for the feedback! Is there anything else?", ""])
def test_on_a_knowledge_agent_the_feedback_answer_never_gets_the_refusal(tmp_path, placement, reply):
    answer = "The lady who helped me was lovely."
    h = watched(kharness(tmp_path, responses=[say(answer, reply)]))
    h.run("thanks, bye")
    h.run(answer)
    settle(h)
    assert h.assistant_texts()[-2:] == [lines.FEEDBACK_ASK, lines.GOODBYE] and lines.knowledge_refusal() not in " ".join(h.assistant_texts())
    assert h.closed and h.deps.closing == "done"


TALK = "You're welcome. Have a lovely day."


def test_on_a_knowledge_agent_a_goodbye_said_then_end_call_gets_only_the_feedback_question(tmp_path, placement):
    words = "That is all, thank you"
    h = watched(kharness(tmp_path, responses=[say_then_call(words, TALK, "end_call")]))
    h.run(words)
    texts = " ".join(h.assistant_texts())
    assert h.assistant_texts()[-1] == lines.FEEDBACK_ASK and lines.knowledge_refusal() not in texts and "lovely" not in texts


def test_on_a_knowledge_agent_the_feedback_answer_said_then_end_call_says_goodbye_once(tmp_path, placement):
    answer = "The lady who helped me was lovely."
    h = watched(kharness(tmp_path, responses=[say_then_call(answer, TALK, "end_call")]))
    h.run("thanks, bye")
    h.run(answer)
    settle(h)
    assert h.assistant_texts().count(lines.GOODBYE) == 1 and h.closed


@pytest.mark.parametrize("tool,args", [("search_knowledge", {"query": "loans"}), ("transfer", {"agent": "products_loans"})])
def test_on_a_knowledge_agent_a_new_request_after_the_ask_with_a_tool_does_not_end_the_call(tmp_path, placement, tool, args):
    q = "Glad you asked. Actually, what about loans?"
    h = watched(kharness(tmp_path, start=load_agent("general_help"), active="general_help", responses=[say_then_call(q, "Sure. One moment.", tool, **args)]))
    h.run("thanks, bye")
    h.run(q)
    settle(h)
    assert lines.GOODBYE not in h.assistant_texts() and not h.closed and h.deps.closing == "answered"


def test_on_a_knowledge_agent_a_new_request_after_the_ask_answered_only_in_words_gets_the_goodbye(tmp_path, placement):
    """Pinned trade-off: a model that only asks back ("What would you like to know?") without searching has no cited words,
    so the turn after the feedback question closes the call. The tool description and prompt tell it to search instead."""
    q = "Actually, what about loans?"
    h = watched(kharness(tmp_path, responses=[say(q, "What would you like to know about loans?")]))
    h.run("thanks, bye")
    h.run(q)
    settle(h)
    assert h.assistant_texts()[-1] == lines.GOODBYE and h.closed


def test_on_a_knowledge_agent_switched_off_thanks_bye_is_the_ack_line(tmp_path, placement, monkeypatch):
    monkeypatch.setenv("SYNAPSE_CLOSING_FEEDBACK", "0")
    h = watched(kharness(tmp_path))
    h.run("thanks, bye")
    assert said(h)[-1] == lines.ACK_LINE and h.llm.requests == []


def _entry(monkeypatch):
    ctx = fake_job_ctx(monkeypatch)
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])
    return ctx, box


def test_after_the_goodbye_the_job_ends_and_the_closed_report_says_goodbye(monkeypatch):
    ctx, box = _entry(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        box[0].closing, box[0].end_reason = "done", "goodbye"
        ctx.session.handlers["close"](None)
        await asyncio.sleep(0.01)
        assert ctx.shutdown_reason == "agent ended"
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.closed_reason == "goodbye" and "room deleted" not in ctx.events


def test_a_caller_hang_up_is_unchanged(monkeypatch):
    ctx, box = _entry(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        ctx.session.handlers["close"](None)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.shutdown_reason is None and "room deleted" not in ctx.events and "closed" in ctx.events


def test_the_goodbye_plays_to_the_end_before_the_session_closes(tmp_path):
    h = watched(harness(tmp_path, audio=1.0, responses=[call(DONE, "end_call"), call("No thanks", "end_call")]))
    h.run(DONE)
    h.run("No thanks")
    idle(h, 5)
    last = [i for i in h.session.history.items if i.type == "message" and i.role == "assistant"][-1]
    assert last.text_content == lines.GOODBYE and not last.interrupted and h.closed
