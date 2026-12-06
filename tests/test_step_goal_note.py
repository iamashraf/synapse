"""Task 19: the agent sees its step goal as one system note at step entry, never in the instructions."""
import asyncio
from pathlib import Path

from fake_llm import call, say
from session_harness import harness
from test_worker_flow import GRAPH, VIEW, flows_for, settle_posts

from synapse.flow import loader, store
from synapse.flow import lines as flow_lines
from synapse.flow.graphview import graph_view
from synapse.workers import lines
from synapse.workers.flow_engine import PositionView

V002 = (Path(__file__).parent.parent / "flows" / "lost_card_line" / "v002.yaml").read_text()
FRONT_GOAL = "Find out what the caller needs and send card problems to the lost card team."
LOST_GOAL = "Help with a lost card; freeze it only after a yes."


def goal_flows(tmp_path, *, front=FRONT_GOAL, lost=LOST_GOAL) -> Path:
    """flows/ copied, with goal_line (lost_card_line v002 plus goals) published and bound to `main`."""
    root = flows_for(tmp_path)
    text = V002.replace("flow: lost_card_line", "flow: goal_line")
    if front:
        text = text.replace("    agent: front_door\n", f"    agent: front_door\n    goal: {front}\n")
    if lost:
        text = text.replace("    agent: lost_card\n", f"    agent: lost_card\n    goal: {lost}\n")
    kw = {"actor": "tester", "channel": "shell", "root": root}
    store.add_candidate("goal_line", text, fmt="yaml", version="v001", **kw)
    store.publish("goal_line", "v001", approval=None, reason="goal test", **kw)
    flow_lines.bind("main", "goal_line", "v001", number=None, label="Main line", exposure="public", approval=None, **kw)
    return root


def goal_notes(h) -> list[str]:
    ctx = h.session.current_agent.chat_ctx
    return [i.text_content for i in ctx.items if i.type == "message" and i.extra.get("step_goal")]


def test_step_goal_note_text():
    assert lines.step_goal_note("Do X.") == "Step goal: Do X."


def test_one_note_after_two_turns_and_instructions_unchanged(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=goal_flows(tmp_path), responses=[say("hi", "Hello."), say("more", "Sure.")])
    settle_posts(h)
    before = h.session.current_agent.instructions
    h.run("hi")
    h.run("more")
    settle_posts(h)
    assert goal_notes(h) == [lines.step_goal_note(FRONT_GOAL)]
    assert h.session.current_agent.instructions == before and FRONT_GOAL not in before


def test_moving_to_a_step_with_a_goal_adds_one_more_note(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=goal_flows(tmp_path), verified=True,
                responses=[call("x", "transfer", target="lost_card"), say(lines.CONTINUE, "I can help.")])
    h.run("x")
    settle_posts(h)
    assert h.engine.view.step == "lost_card"
    assert goal_notes(h) == [lines.step_goal_note(LOST_GOAL)]  # the handoff context carries no earlier system note
    assert LOST_GOAL not in h.session.current_agent.instructions


def test_the_same_agent_moving_to_another_step_gets_that_steps_goal(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=goal_flows(tmp_path), responses=[say("hi", "Hello.")])
    h.run("hi")
    agent = h.session.current_agent
    h.runner.run(agent.use_step(agent._step.model_copy(update={"goal": "Another goal."})))
    assert goal_notes(h) == [lines.step_goal_note("Another goal.")]  # the earlier step's goal is no longer in effect


def test_a_step_without_a_goal_adds_no_note(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=goal_flows(tmp_path, front=""), responses=[say("hi", "Hello.")])
    h.run("hi")
    settle_posts(h)
    assert goal_notes(h) == []


def test_position_view_carries_the_goal():
    doc = loader.load_text(V002.replace("    agent: front_door\n", f"    agent: front_door\n    goal: {FRONT_GOAL}\n"), fmt="yaml")
    assert PositionView.from_view(VIEW, graph_view(doc)).goal == FRONT_GOAL
    assert PositionView.from_view(VIEW, GRAPH).goal == ""
    assert PositionView.from_view(VIEW).goal == ""


def test_a_move_to_a_step_without_a_goal_leaves_no_goal_in_effect(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=goal_flows(tmp_path), responses=[say("hi", "Hello.")])
    h.run("hi")
    agent = h.session.current_agent
    h.runner.run(agent.use_step(agent._step.model_copy(update={"goal": "Another goal."})))
    h.runner.run(agent.use_step(agent._step.model_copy(update={"goal": ""})))
    assert goal_notes(h) == []
    h.runner.run(agent.use_step(agent._step.model_copy(update={"goal": "Third goal."})))
    assert goal_notes(h) == [lines.step_goal_note("Third goal.")]


def test_an_agent_built_from_another_agents_context_drops_its_goal(tmp_path):
    from synapse.workers.lost_card import LostCard
    h = harness(tmp_path, engine=True, flows_root=goal_flows(tmp_path, lost=""), verified=True, responses=[say("hi", "Hello.")])
    h.run("hi")
    step = h.engine.agent_step("lost_card")
    assert step.goal == "" and goal_notes(h) == [lines.step_goal_note(FRONT_GOAL)]
    async def swap():  # as flow_steps does when another agent serves the new step
        h.session.update_agent(LostCard(step=step, chat_ctx=h.session.current_agent.chat_ctx.copy()))
        await asyncio.sleep(0.1)
    h.runner.run(swap())
    assert isinstance(h.session.current_agent, LostCard) and goal_notes(h) == []
