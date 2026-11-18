"""The simulator's tier shortcut (sim/runner.py) must stay out of live code: nothing outside synapse/sim and synapse/loop imports them."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_nothing_outside_sim_and_loop_imports_them():
    bad = []
    for p in sorted((ROOT / "synapse").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith(("synapse/sim/", "synapse/loop/")):
            continue
        for n in ast.walk(ast.parse(p.read_text())):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            if isinstance(n, ast.ImportFrom) and n.module == "synapse":
                names += [f"synapse.{a.name}" for a in n.names]
            if any(x.split(".")[:2] in (["synapse", "sim"], ["synapse", "loop"]) for x in names):
                bad.append(rel)
    assert not bad, bad
