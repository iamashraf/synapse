"""A voice call on the general line (general_line v002, the version the live stack binds) asks "What are your mortgage rates?".
The v006 front door prompt names three teams, but this front step has one transfer edge, general_help. The model picks
products_loans, the worker refuses it, and before the fix the refusal pointed back at the prompt's Tools section, so the model
could only give up and call request_human, which spoke the "no one on the team free" line. The refusal now names the teams this
step has. The scripted model below does what that refusal lets it do: transfer to a team the refusal names, or give up."""
import pytest

from fake_llm import FakeLLM, call, say
from flow_registry_fixtures import committed_flows
from session_harness import harness
from test_knowledge_agents import FakeKnowledge, ok, psg
from test_worker_flow import flow_now, settle_posts

from synapse.flow import lines as flow_lines, store
from synapse.workers.base import NO_SUCH_AGENT_HEAD
from synapse.workers.escalation_lines import ESCALATION, UNAVAILABLE
from synapse.workers.knowledge import GeneralHelp
from synapse.workers.lines import CONTINUE, REGULATED_OFFER, transfer_line

QM = "What are your mortgage rates?"
MORTGAGE = ok(psg("mortgage-fixed-rate#2", text="A 2 year fix up to 75% LTV is 4.49%.", document="Fixed Rate Mortgage"))


class RefusalReader(FakeLLM):
    """After a refused transfer: a team the refusal names, else request_human (what the real model did on the live call)."""

    def next_response(self, key):
        if key.startswith(NO_SUCH_AGENT_HEAD):
            return call(key, "transfer", target="general_help") if "general_help" in key \
                else call(key, "request_human", reason="cannot_help")
        return super().next_response(key)


def general_line(tmp_path):
    root = committed_flows(tmp_path)
    if "v002" not in store._read_registry(root).flows["general_line"].versions:  # committed as a file, not yet registered
        v002 = root / "general_line" / "v002.yaml"
        text = v002.read_text()
        v002.unlink()
        store.add_candidate("general_line", text, fmt="yaml", actor="tester", channel="shell", root=root)
        store.publish("general_line", "v002", actor="tester", channel="shell", approval=None, reason="test", root=root)
    flow_lines.bind("main", "general_line", "v002", number=None, label="Main line", exposure="public", approval=None,
                    actor="tester", channel="shell", root=root)
    return root


def test_a_voice_mortgage_rate_question_on_the_general_line_reaches_general_help_with_a_cited_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")  # as live: before the fix this call said ESCALATION["nobody"] (nobody signed in)
    model = RefusalReader([call(QM, "transfer", target="products_loans"),
                           say(CONTINUE, "A 2 year fix up to 75% LTV is 4.49% [1].")])
    h = harness(tmp_path, engine=True, flows_root=general_line(tmp_path), llm=model)  # channel voice, unverified
    fk = FakeKnowledge({QM: MORTGAGE})
    h.deps.knowledge = fk.client(h.call_id, "front_door")
    h.run(QM)
    settle_posts(h)

    refused = next(o for o in h.tool_outputs() if o.startswith("No such"))
    assert refused == "No such agent at this step. The teams you can transfer to here: general_help."  # not the human edge
    said = h.assistant_texts()
    assert not any(t in said for t in (ESCALATION["nobody"], ESCALATION["queued"], UNAVAILABLE, REGULATED_OFFER))
    assert type(h.session.current_agent) is GeneralHelp and flow_now(h)["step"] == "help"
    assert transfer_line("general_help") in said
    assert [q for q, _ in fk.calls] == [QM]  # the question asked at the front door, searched once
    assert said[-1].startswith("A 2 year fix up to 75% LTV is 4.49%.")


@pytest.mark.parametrize("asked", ["My husband died last month, what are your mortgage rates?",
                                   "I was scammed out of my savings, what are your mortgage rates?",
                                   "I have a disability, what are your mortgage rates?"])
def test_a_regulated_question_sent_on_by_the_refusal_still_gets_the_human_offer(tmp_path, asked):
    """Before the fix a refused transfer on this line ended at request_human; now it reaches general_help, which must still
    offer a person for a regulated topic (bereavement, fraud, vulnerability)."""
    model = RefusalReader([call(asked, "transfer", target="products_loans"),
                           say(CONTINUE, "A 2 year fix up to 75% LTV is 4.49% [1].")])
    h = harness(tmp_path, engine=True, flows_root=general_line(tmp_path), llm=model)
    h.deps.knowledge = FakeKnowledge({asked: MORTGAGE}).client(h.call_id, "front_door")
    h.run(asked)
    settle_posts(h)
    assert type(h.session.current_agent) is GeneralHelp
    assert REGULATED_OFFER in " ".join(h.assistant_texts())


def test_a_reworded_rate_question_answered_with_an_opener_is_still_spoken_with_its_citation(tmp_path):
    """D1 (live): "Sure." before the cited fact replaced the whole answer with the "don't have that" refusal."""
    asked = "Can you tell me the current interest rate on a home loan?"
    model = RefusalReader([call(asked, "transfer", target="general_help"),
                           say(CONTINUE, "Sure. A 2 year fix up to 75% LTV is 4.49% [1].")])
    h = harness(tmp_path, engine=True, flows_root=general_line(tmp_path), llm=model)
    h.deps.knowledge = FakeKnowledge({asked: MORTGAGE}).client(h.call_id, "front_door")
    h.run(asked)
    settle_posts(h)
    assert h.assistant_texts()[-1].startswith("A 2 year fix up to 75% LTV is 4.49%.")
