"""The simulator's tier shortcut (sim/runner.py) must stay out of live code: nothing outside synapse/sim and synapse/loop imports them.
The banned names come from the imported packages, so a folder move breaks this file's import instead of banning a path nobody uses."""
import ast
from pathlib import Path

import synapse.loop
import synapse.sim
from scan_roots import ROOT, SYNAPSE, scan

HOMES = (synapse.sim, synapse.loop)
BANNED = tuple(m.__name__ for m in HOMES)
HOME_DIRS = tuple(Path(m.__file__).parent for m in HOMES)


def importers_of_banned(source: str) -> bool:
    for n in ast.walk(ast.parse(source)):
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
        if isinstance(n, ast.ImportFrom) and n.module == "synapse":
            names += [f"synapse.{a.name}" for a in n.names]
        if any(".".join(x.split(".")[:2]) in BANNED for x in names):
            return True
    return False


def test_the_matcher_catches_each_import_form_and_leaves_others():
    for bad in ("import synapse.sim", "import synapse.loop.replay", "from synapse.sim import runner", "from synapse import loop",
                "from synapse.sim.grade import ScenarioResult"):
        assert importers_of_banned(bad), bad
    for good in ("import synapse.simulation", "from synapse import guard", "import os"):
        assert not importers_of_banned(good), good


def test_the_homes_exist_and_are_used():
    assert all(d.is_dir() for d in HOME_DIRS)
    users = [p for d in HOME_DIRS for p in scan(d, "*.py", 3) if importers_of_banned(p.read_text())]
    assert users, "nothing in sim or loop imports sim or loop: the matcher found no import at all"


def test_nothing_outside_sim_and_loop_imports_them():
    bad = [p.relative_to(ROOT).as_posix() for p in scan(SYNAPSE, "*.py", 400)
           if not any(d in p.parents for d in HOME_DIRS) and importers_of_banned(p.read_text())]
    assert not bad, bad
