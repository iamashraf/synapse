"""A flows/ copy with a published schema-2 flow that uses state, set, when and a call step, and its call target, bound to
the public line `graph`. Not a test."""
import os
from pathlib import Path

from flow_registry_fixtures import ACTOR, CHANNEL, clock
from synapse.flow import lines, store
from seeded import CATALOGUE

GRAPH_LINE = """\
schema: 2
flow: graph_line
description: Front door, then the lost-card team; a refused freeze marks the card credit and a later timeout hands the call on.
start: front
state:
  card_kind: {type: enum, values: [debit, credit], default: debit}
  tries: {type: int, default: 0, reducer: add}
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 500
    timeout_s: 1800
    on: {handoff_lost_card: lost_card, timeout: bye, max_turns: bye}
    set: {handoff_lost_card: {tries: 1}}
    lines: {handoff_lost_card: TRANSFER_LINE}
  lost_card:
    type: agent
    agent: lost_card
    tools: [list_cards, request_freeze, recall_memory]
    max_turns: 500
    timeout_s: 1800
    on: {handoff_front_door: front, confirm_request_freeze: freeze_confirm, timeout: bye, max_turns: bye}
    when:
      timeout: [{key: card_kind, eq: credit, to: handover}]
    lines: {handoff_front_door: BACK_AT_MENU, confirm_request_freeze: READBACK}
  freeze_confirm:
    type: confirm
    action: request_freeze
    timeout_s: 120
    on: {yes: freeze, no: lost_card, unclear: lost_card, failed: lost_card, timeout: lost_card}
    set: {no: {card_kind: credit, tries: 1}}
    lines: {no: FREEZE_NOT_CONFIRMED, unclear: FREEZE_NOT_CONFIRMED, failed: FREEZE_FAILED, timeout: FREEZE_NOT_CONFIRMED}
  freeze:
    type: action
    action: freeze_card
    timeout_s: 30
    on: {ok: lost_card, refused: lost_card, error: lost_card}
    lines: {ok: FROZEN_LINE, refused: FREEZE_FAILED, error: FREEZE_UNKNOWN}
  handover:
    type: call
    flow: graph_target
    carry: [card_kind, tries]
    on: {error: human}
  human: {type: escalate, queue: general}
  bye: {type: end}
"""

GRAPH_TARGET = """\
schema: 2
flow: graph_target
description: The front door again, for a caller handed on by graph_line, with the card kind and the count carried.
start: front
state:
  card_kind: {type: enum, values: [debit, credit], default: debit}
  tries: {type: int, default: 0, reducer: add}
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 500
    timeout_s: 1800
    on: {timeout: bye, max_turns: bye}
    set: {timeout: {tries: 1}}
  bye: {type: end}
"""


def graph_flows(tmp: Path) -> Path:
    """Publishes graph_target then graph_line (the gate needs FLOW_EXEC=graph) and binds `graph` to graph_line v001."""
    import shutil
    root = tmp / "flows"
    if root.exists():
        return root
    shutil.copytree(store.FLOWS_ROOT, root)
    before = os.environ.get("FLOW_EXEC")
    os.environ["FLOW_EXEC"] = "graph"
    try:
        for flow, text in (("graph_target", GRAPH_TARGET), ("graph_line", GRAPH_LINE)):
            store.add_candidate(flow, text, fmt="yaml", actor=ACTOR, channel=CHANNEL, now=clock, root=root, cat=CATALOGUE)
            store.publish(flow, "v001", actor=ACTOR, channel=CHANNEL, approval=None, reason="ready", now=clock, root=root, cat=CATALOGUE)
    finally:
        if before is None:
            os.environ.pop("FLOW_EXEC", None)
        else:
            os.environ["FLOW_EXEC"] = before
    lines.bind("graph", "graph_line", "v001", number=None, label="Graph line", exposure="public", approval=None,
               actor=ACTOR, channel=CHANNEL, root=root)
    return root
