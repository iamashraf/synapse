"""One honest line for each way a knowledge turn ends without an answer. No document answer (below the floor, or every sentence
unsupported by a shown passage): "I do not have that in our documents" and the person offer. A model fault (no first token, a failed call, a check that
raised, the turn limit): "I could not finish that just now" and the person offer, never the documents line. No retry-only dead end."""
import asyncio

import pytest
from livekit.agents import APIConnectOptions
from fake_llm import FakeLLM, say as llm_say
from test_knowledge_agents import Q, SWIFT, kharness
from test_model_failure import ScriptedLLM

from synapse.knowledge.check import KnowledgeCheck
from synapse.workers import base, lines
from synapse.workers.lines import HUMAN_OFFER

NO_ANSWER = "Sorry, I do not have that in our documents. " + HUMAN_OFFER
FAULT = "I could not finish that just now. " + HUMAN_OFFER
UNSUPPORTED = "Every account is free for students."


class Scripted(ScriptedLLM):
    def __init__(self, steps, responses):
        FakeLLM.__init__(self, responses)
        self.steps = list(steps)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.2)
    monkeypatch.setattr(base, "HANDOFF_FIRST_TOKEN_DEADLINE", 0.2)


def record(h):
    return h.session.current_agent.grounding._open


def run(tmp_path, steps=("ok",), reply=UNSUPPORTED):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, llm=Scripted(steps, [llm_say(Q, reply)]))
    h.session.conn_options.llm_conn_options = APIConnectOptions(max_retry=0, timeout=5.0)
    h.run(Q)
    return h


def test_a_reply_with_no_supported_sentence_says_the_documents_line_and_the_offer(tmp_path):
    h = run(tmp_path)
    assert h.assistant_texts()[-1] == NO_ANSWER
    assert h.deps.grounding["status"] == "uncited" and record(h)["status"] == "replaced"


def test_the_below_floor_label_stays_for_a_refusal_in_code(tmp_path):
    from test_knowledge_agents import NOT_IN_CONTEXT
    h = kharness(tmp_path, knowledge={"who won the football": NOT_IN_CONTEXT}, channel="chat")
    h.run("who won the football")
    assert h.deps.grounding["status"] == "refused_below_floor"


def test_a_slow_first_token_gets_a_waiting_line_not_the_trouble_line_and_ends_the_same(tmp_path):
    h = run(tmp_path, steps=[0.6])
    said = " ".join(h.assistant_texts())
    assert lines.MODEL_TROUBLE not in said and said.endswith(NO_ANSWER)
    assert h.deps.grounding["status"] == "uncited"


def test_the_spoken_answer_does_not_depend_on_the_latency(tmp_path_factory):
    outs = {record(run(tmp_path_factory.mktemp("d"), steps=[s]))["spoken"] for s in ("ok", 0.05, 0.6)}
    assert outs == {NO_ANSWER}


def test_a_call_that_fails_before_any_token_says_the_fault_line_and_the_offer(tmp_path):
    h = run(tmp_path, steps=["fail"])
    spoken = h.assistant_texts()[-1]
    assert spoken == FAULT and "documents" not in spoken and lines.MODEL_TROUBLE not in spoken
    assert h.deps.grounding["status"] == "model_error" and record(h)["status"] == "model_error"
    assert h.session.current_agent.grounding._pending is not None  # the offer is armed: a yes reaches a person


def test_a_check_that_raises_says_the_fault_line_and_the_offer(tmp_path, monkeypatch):
    def boom(self, sentence):
        raise RuntimeError("check bug")
    monkeypatch.setattr(KnowledgeCheck, "push", boom)
    h = run(tmp_path)
    assert h.assistant_texts()[-1] == FAULT and h.deps.grounding["status"] == "model_error"


def test_a_reply_past_the_turn_limit_says_the_fault_line_and_the_offer(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "TURN_WALL_S", 0.4)
    h = run(tmp_path, steps=[3])
    assert h.assistant_texts()[-1].endswith(FAULT) and lines.MODEL_TROUBLE not in " ".join(h.assistant_texts())
    assert h.deps.grounding["status"] == "model_error"
