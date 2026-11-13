"""Shared flow fixtures: the example flow as text, as plain data, and a one-call mutator."""
import copy
import json

import yaml

from synapse.flow import loader
from synapse.flow.model import FlowDoc

EXAMPLE = """\
schema: 1
flow: lost_card_line          # [a-z][a-z0-9_]{0,31}
description: Front door, then the lost-card team.
start: front
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_lost_card: lost_card, timeout: bye, max_turns: bye}
  lost_card:
    type: agent
    agent: lost_card
    tools: [list_cards, request_freeze, recall_memory]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_front_door: front, confirm_request_freeze: freeze_confirm, timeout: bye, max_turns: bye}
  freeze_confirm:
    type: confirm
    action: request_freeze
    timeout_s: 120
    on: {yes: lost_card, no: lost_card, unclear: lost_card, failed: lost_card, timeout: lost_card}
  bye: {type: end}
"""


def example_data() -> dict:
    return yaml.load(EXAMPLE, Loader=loader._StrictLoader)  # plain data for building variants


def doc_from(data: dict) -> FlowDoc:
    return loader.load_text(json.dumps(data), fmt="json")


def mutate(fn=None, **top) -> FlowDoc:
    """The example flow with `fn(data)` applied to its plain data, then loaded through the strict loader."""
    data = copy.deepcopy(example_data())
    data.update(top)
    if fn:
        fn(data)
    return doc_from(data)
