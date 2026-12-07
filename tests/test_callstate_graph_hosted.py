"""Call-state's hosted graph shape: every step with edges waits, so one resume is one machine transition. A random walk
over all 22 flow files gives the machine's target and seq == transitions + 1 after every move. Memory saver only."""
import random
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from synapse.callstate import graphhost as gh
from synapse.flow import loader, machine
from synapse.workers.flow_graph import initial_state

ROOT = Path(__file__).resolve().parents[1]
FLOW_FILES = sorted(ROOT.glob("flows/*/v*.yaml"))
STEP_S = 10**7  # the clock jumps past any step timeout between moves


@pytest.mark.parametrize("path", FLOW_FILES, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_a_random_walk_moves_the_graph_exactly_as_the_machine(path):
    d, _ = loader.load_file(path)
    g = gh.GraphCache(hosted=True).get(d, loader.sha256(d))
    rng, binder = random.Random(path.name), gh.MemoryBinder()
    for walk in range(5):
        thread = f"w{walk}"
        ctx = gh.RunCtx(thread, lambda step, state: None, d)
        move = gh.start(g, binder, thread, initial_state(d), ctx)
        pos = machine.start(d, 0)
        assert move.values["step"] == pos.step and move.values["seq"] == pos.transitions + 1
        for n in range(1, 41):
            on = d.steps[pos.step].on
            if not on:
                assert not move.waiting
                break
            assert move.next == (f"{pos.step}__wait",)
            event = rng.choice(sorted(on))
            pos = machine.apply(d, pos, event, n * STEP_S)
            move = gh.dispatch(g, binder, thread, event, ctx)
            assert move.values["step"] == pos.step and move.values["seq"] == pos.transitions + 1, (event, pos)


def test_a_thread_rebuilt_at_a_position_takes_the_next_event_there():
    """The realign path: a position moved without the graph (resume, unconfirm, an undo) rebuilds the head there, and the
    next resume is consumed by that step's wait node, on a live head and on a finished one."""
    d, _ = loader.load_file(ROOT / "flows/lost_card_line/v002.yaml")
    g, binder = gh.GraphCache(hosted=True).get(d, loader.sha256(d)), gh.MemoryBinder()
    ctx = gh.RunCtx("t", lambda step, state: None, d)
    gh.start(g, binder, "t", initial_state(d), ctx)
    gh.resync(g, binder, "t", {"step": "freeze_confirm", "event": None, "seq": 7}, as_node="freeze_confirm__enter")
    move = gh.dispatch(g, binder, "t", "yes", ctx)
    assert (move.values["step"], move.values["seq"], move.next) == ("freeze", 8, ("freeze__wait",))
    gh.resync(g, binder, "u", {"step": "lost_card", "event": None, "seq": 3}, as_node="lost_card__enter")  # empty thread
    move = gh.dispatch(g, binder, "u", "timeout", ctx)
    assert (move.values["step"], move.next) == ("bye", ())
    gh.resync(g, binder, "u", {"step": "lost_card", "event": None, "seq": 9}, as_node="lost_card__enter")  # finished thread
    move = gh.dispatch(g, binder, "u", "confirm_request_freeze", ctx)
    assert (move.values["step"], move.values["seq"], move.next) == ("freeze_confirm", 10, ("freeze_confirm__wait",))
