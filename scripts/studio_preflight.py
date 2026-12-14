"""Before a deploy: what this code would refuse in a studio store that is live now. Read-only, no network: it reads a
private copy of the database. Prints names and rule codes, never definition text. Exit 1 when it lists anything.

  studio_preflight.py [DB]   DB: a studio.db file (a backup's copy works); default STUDIO_DB, as the studio service reads it

Exit 2: usage or no database; exit 3: the database schema is newer than this code, so nothing was scanned.

It lists:
  - agents whose scenario or red team system_extra the gate now refuses (evals.cases.split_system_extra, with the live
    agents' menus), or whose title serves as the menu and fails the menu checks: the live version's next eval, red team
    rerun or new version fails closed until it is edited. Versions that are not active are listed too: a retired one
    (once active) is marked "(rollback source)", as a rollback from it is refused the same way; any other is marked by
    its state, "(candidate)" (its activation is refused) or "(rejected)";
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
from synapse.studio.blocks.agent import AgentDef, team_menus, title_menu_issues  # noqa: E402
from synapse.studio.blocks.tool import ToolDef, spec_of  # noqa: E402
from synapse.studio.service import studio_db  # noqa: E402
from synapse.studio.store import Store, StoreError  # noqa: E402


def _parsed(v, found: list[str], label: str = ""):
    try:
        return {"agent": AgentDef, "tool": ToolDef}[v.kind].model_validate(v.body)
    except ValueError:
        found.append(f"{v.kind} {v.name} {v.version}{label}: the body no longer parses")
        return None


def _older_agents(store: Store, found: list[str]) -> list[tuple[str, str, AgentDef]]:
    """Every agent version that is not active, labelled by state: rollback_candidate can start from any of them, and only a
    retired one was once active."""
    out = []
    for name in (n for k, n in store.objects() if k == "agent"):
        after = None
        while True:
            page = store.list_versions("agent", name, after=after, limit=200)
            for v in page.items:
                label = " (rollback source)" if v.state == "retired" else f" ({v.state})"
                if v.state != "active" and (a := _parsed(v, found, label)):
                    out.append((name, v.version + label, a))
            if (after := page.next) is None:
                break
    return out


def scan(store: Store) -> list[str]:
    found, agents, tools = [], {}, {}
    for v in store.all_active():
        if v.kind in ("agent", "tool") and (m := _parsed(v, found)) is not None:
            (agents if v.kind == "agent" else tools)[v.name] = (v.version, m)
    menus = team_menus({n: a for n, (_, a) in agents.items()})
    for name, ver, a in [*((n, ver, a) for n, (ver, a) in sorted(agents.items())), *_older_agents(store, found)]:
        for kind, tests in (("scenarios", a.scenarios), ("red_team", a.red_team)):
            for t in tests:
                try:
                    if t.system_extra:
                        split_system_extra(t.system_extra, t.id, menus)
                except ValueError as e:
                    found.append(f"agent {name} {ver}: {kind} {e}")
        found += [f"agent {name} {ver}: title {i.code}" for i in title_menu_issues(a)]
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
        try:
            store = Store(copy)
        except StoreError:  # exit 1 means "found something"; this is "could not look"
            print("the studio database schema is newer than this code: run the preflight from the code that wrote it, "
                  "or deploy that code first", file=sys.stderr)
            return 3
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
