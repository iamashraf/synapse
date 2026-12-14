"""Before a deploy: what this code would refuse in a studio store that is live now. Read-only, no network: it reads a
private copy of the database. Prints names and rule codes, never definition text. Exit 1 when it lists anything.

  studio_preflight.py [DB]   DB: a studio.db file (a backup's copy works); default STUDIO_DB, as the studio service reads it

It lists:
  - live agents whose scenario or red team system_extra the gate now refuses (evals.cases.split_system_extra, with the
    live agents' menus): their next eval, red team rerun or rollback fails closed until the scenario is edited;
  - live tools with a param pattern the screen flags: the next bundle build drops each one, and the agents that grant it.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup_store import vacuum_into  # noqa: E402  read-only open, with the WAL fallback

from synapse.evals.cases import split_system_extra  # noqa: E402
from synapse.guard import screen  # noqa: E402
from synapse.studio.blocks.agent import AgentDef, team_menus  # noqa: E402
from synapse.studio.blocks.tool import ToolDef, spec_of  # noqa: E402
from synapse.studio.service import studio_db  # noqa: E402
from synapse.studio.store import Store  # noqa: E402


def scan(store: Store) -> list[str]:
    found, agents, tools = [], {}, {}
    for v in store.all_active():
        model = {"agent": AgentDef, "tool": ToolDef}.get(v.kind)
        if model is None:
            continue
        try:
            (agents if v.kind == "agent" else tools)[v.name] = (v.version, model.model_validate(v.body))
        except ValueError:
            found.append(f"{v.kind} {v.name} {v.version}: the body no longer parses")
    menus = team_menus({n: a for n, (_, a) in agents.items()})
    for name, (ver, a) in sorted(agents.items()):
        for kind, tests in (("scenarios", a.scenarios), ("red_team", a.red_team)):
            for t in tests:
                try:
                    if t.system_extra:
                        split_system_extra(t.system_extra, t.id, menus)
                except ValueError as e:
                    found.append(f"agent {name} {ver}: {kind} {e}")
    for name, (ver, td) in sorted(tools.items()):
        spec = spec_of(td)
        bad = [p.name for p in (spec.params if spec else []) if p.pattern and screen(p.pattern).flagged]
        if bad:
            grants = sorted(n for n, (_, a) in agents.items() if name in a.grants)
            found.append(f"tool {name} {ver}: param pattern flagged by the screen ({', '.join(bad)}); "
                         f"granted by: {', '.join(grants) or 'none'}")
    return found


def main(argv: list[str], env=os.environ) -> int:
    if len(argv) > 1:
        print("usage: studio_preflight.py [DB]", file=sys.stderr)
        return 2
    db = Path(argv[0]) if argv else studio_db(env)
    if not db.is_file():
        print(f"no studio database at {db}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as t:
        copy = Path(t) / "studio.db"
        vacuum_into(db, copy)  # Store opens read-write and migrates: it only ever sees this copy
        store = Store(copy)
        try:
            found = scan(store)
        finally:
            store.close()
    for line in found:
        print(line)
    print(f"{len(found)} found")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
