"""A temp copy of flows/ with `main` bound to a replace-card flow whose order goes through a `review` step. Built through the
flow store's own add and publish (validation and gate), in the temp root only: the committed registry is never touched."""
import shutil
from datetime import UTC, datetime
from pathlib import Path

from synapse.flow import lines, store
from seeded import CATALOGUE

REVIEW_FLOW = """schema: 1
flow: replace_card_line
description: Replace a card; a colleague reviews the order before the caller is asked.
start: front
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification, verify_caller]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_lost_card: replace, timeout: bye, max_turns: bye}
    lines: {handoff_lost_card: TRANSFER_LINE}
  replace:
    type: agent
    agent: lost_card
    tools: [list_cards, order_replacement_card]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_front_door: front, confirm_order_replacement_card: order_review, timeout: bye, max_turns: bye}
    lines: {handoff_front_door: BACK_AT_MENU}
  order_review:
    type: review
    action: order_replacement_card
    timeout_s: 90
    on: {approved: order_confirm, edited: order_confirm, rejected: replace, timeout: replace}
  order_confirm:
    type: confirm
    action: order_replacement_card
    timeout_s: 120
    on: {yes: replace, no: replace, unclear: replace, failed: replace, timeout: replace}
  bye: {type: end}
"""


def _now() -> datetime:
    return datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)


def review_flows(tmp: Path) -> Path:
    root = tmp / "review_flows"
    if not root.exists():
        shutil.copytree(store.FLOWS_ROOT, root)
        ch = store.add_candidate("replace_card_line", REVIEW_FLOW, fmt="yaml", actor="tester", channel="shell", now=_now, root=root,
                                version="v900", cat=CATALOGUE)
        store.publish("replace_card_line", ch.version, actor="tester", channel="shell", approval=None, reason="review test",
                      now=_now, root=root, cat=CATALOGUE)
        lines.bind("main", "replace_card_line", ch.version, number=None, label="Main line", exposure="public", approval=None,
                   actor="tester", channel="shell", root=root)
    return root
