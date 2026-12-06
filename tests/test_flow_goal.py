"""AgentStep.goal: optional, bounded, one line, and it may not name a tool the step does not grant."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from flow_fixtures import mutate
from synapse.flow.graphview import graph_view
from synapse.flow.loader import FlowFormatError, sha256
from synapse.flow.validate import validate_policy

ROOT = Path(__file__).resolve().parent.parent
ENV = {**os.environ, "PYTHONPATH": "."}


def with_goal(goal: str, step: str = "front"):
    def f(d):
        d["steps"][step]["goal"] = goal
    return mutate(f)


def goal_issues(doc) -> list[tuple[str, str]]:
    return [(i.code, i.step) for i in validate_policy(doc) if i.code.startswith("goal_")]


def test_empty_goal_keeps_sha():
    doc = mutate()
    assert all("goal" not in n for n in graph_view(doc)["nodes"])
    assert sha256(with_goal("")) == sha256(doc)


def test_a_goal_changes_the_sha_and_reaches_the_graph_view():
    doc = with_goal("Find out why the caller rang.")
    assert sha256(doc) != sha256(mutate())
    assert graph_view(doc)["nodes"][0]["goal"] == "Find out why the caller rang."


def test_over_length_goal_is_refused_by_the_loader():
    with pytest.raises(FlowFormatError):
        with_goal("a" * 201)
    assert goal_issues(with_goal(("Help the caller. " * 12)[:200])) == []


def test_goal_with_a_newline_is_refused():
    assert ("goal_invalid", "front") in goal_issues(with_goal("Help the caller.\nThen end."))


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x0b"])
def test_goal_with_a_unicode_line_separator_is_refused(sep):
    assert ("goal_invalid", "front") in goal_issues(with_goal(f"Help the caller.{sep}Then end."))


def test_whitespace_only_goal_is_refused():
    assert ("goal_invalid", "front") in goal_issues(with_goal("   "))


def test_goal_naming_a_listed_tool_passes():
    assert goal_issues(with_goal("Run list_cards first, then request_freeze if asked.", "lost_card")) == []


def test_a_handoff_edge_grants_transfer_in_the_goal():
    assert goal_issues(with_goal("Transfer card problems to the lost card team.")) == []
    def f(d):
        d["steps"]["front"]["on"] = {"timeout": "bye", "max_turns": "bye"}
        d["steps"]["front"]["goal"] = "Never transfer the call."
    assert ("goal_names_tool", "front") in goal_issues(mutate(f))


def test_a_connector_tool_name_is_matched_as_an_identifier_never_as_a_plain_word():
    from dataclasses import replace
    from synapse.flow.catalogue import DEFAULT
    cat = replace(DEFAULT, connectors=frozenset({"help", "branch_hours"}))  # "help": a row from before names needed an underscore

    def issues(goal):
        return [(i.code, i.step) for i in validate_policy(with_goal(goal), cat) if i.code.startswith("goal_")]
    assert issues("Help the caller with their card.") == []  # a later registration never breaks an unchanged goal
    assert issues("Never use branch_hours here.") == [("goal_names_tool", "front")]


def test_goal_naming_an_ungranted_tool_is_refused_in_a_fresh_process():
    code = (
        "import sys\n"
        "sys.path.insert(0, 'tests')\n"
        "from flow_fixtures import mutate\n"
        "from synapse.flow.validate import validate_policy\n"
        "def f(d): d['steps']['front']['goal'] = 'Never call request_freeze here.'\n"
        "codes = [(i.code, i.step) for i in validate_policy(mutate(f))]\n"
        "assert ('goal_names_tool', 'front') in codes, codes\n"
        "def g(d): d['steps']['lost_card']['goal'] = 'Never end_call.'\n"
        "assert ('goal_names_tool', 'lost_card') in [(i.code, i.step) for i in validate_policy(mutate(g))]\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env=ENV)
    assert r.returncode == 0, r.stderr


def test_validate_imports_in_a_fresh_interpreter():
    r = subprocess.run([sys.executable, "-c", "import synapse.flow.validate"], cwd=ROOT, capture_output=True, text=True,
                       env=ENV)
    assert r.returncode == 0, r.stderr
