"""The seed agents as tests use them. tests/fixtures/seed is a copy of seed/studio/ (test_seeded keeps the two equal), and
CATALOGUE is the flow catalogue a studio seeded from it serves, built here without running the lifecycle (test_seeded
checks it against a real seeded store)."""
import os
from dataclasses import replace
from functools import cache
from pathlib import Path

from synapse.flow.catalogue import Catalogue
from synapse.studio.activeset import ActiveSet
from synapse.studio.load_agent import seed_activeset

SEED = Path(__file__).parent / "fixtures" / "seed"


@cache
def activeset() -> ActiveSet:
    return seed_activeset(SEED)


CATALOGUE: Catalogue = activeset().to_flow_catalogue()


async def studio_catalogue(request, who) -> Catalogue:
    """FlowsConfig.catalogue for a console with no studio service: the seeded catalogue."""
    return CATALOGUE


def without(*names: str) -> Catalogue:
    """CATALOGUE as a studio serves it once `names` are no longer active."""
    gone = frozenset(names)
    return replace(CATALOGUE, agents=CATALOGUE.agents - gone,
                   tools=tuple(replace(t, agents=t.agents - gone) for t in CATALOGUE.tools))


def lost_card_view():
    """call-state's policy view of a call that pinned the front_door and lost_card seeds. Built per use: the tiers read the voice switch."""
    from synapse.callstate.studiopin import pin_agents
    from synapse.policy.agent_view import AgentView
    locks = {f"agent:{n}": activeset().agents[n][0] for n in ("front_door", "lost_card")}
    return AgentView(pin_agents({k: {"version": v.version, "sha256": v.sha256} for k, v in locks.items()}, activeset()))


_template: list[Path] = []


def _seed_into(path: str) -> None:
    from synapse.studio import bundle, seed
    from synapse.studio.audit import StudioAudit
    from synapse.studio.ops import Studio
    from synapse.studio.service import make_validators
    from synapse.studio.store import Store
    from test_studio_api_foundation import Chain
    store = Store(Path(path))
    seed.seed(Studio(store, StudioAudit(Chain()), make_validators(store), lambda: frozenset(),
                     lambda: bundle.store_activeset(store), owner_os_user=None), root=SEED)
    store.close()


def seeded_db(path: Path) -> Path:
    """A studio store at `path` that the seed (tests/fixtures/seed) released into through the real ops. The seed runs once
    per process, in a child process so no test's patches (a tightened risk table) reach it; each caller gets a copy."""
    import sqlite3
    import subprocess
    import sys
    import tempfile

    if not _template:
        t = Path(tempfile.mkdtemp(prefix="seeded_studio_")) / "studio.db"
        here = Path(__file__).parent
        subprocess.run([sys.executable, "-c", f"from seeded import _seed_into; _seed_into({str(t)!r})"], cwd=here,
                       env={**os.environ, "PYTHONPATH": f"{here}{os.pathsep}{here.parent}"}, check=True, timeout=120)
        _template.append(t)
    src, dst = sqlite3.connect(_template[0]), sqlite3.connect(path)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return path


@cache
def snapshot():
    """The seeded studio's published bundle as call-state reads it, written once per process and shared: nobody publishes
    to it again, so tests only read it."""
    import tempfile
    from datetime import UTC, datetime

    from synapse.audit.keys import KeyRing, keygen
    from synapse.callstate.studiosnap import StudioSnapshot
    from synapse.prompts.registry import PROMPTS_ROOT
    from synapse.studio import bundle
    from synapse.studio.store import Store

    d = Path(tempfile.mkdtemp(prefix="seeded_bundle_"))
    keygen(d / "keys")
    store = Store(seeded_db(d / "studio.db"))
    try:
        bundle.write_bundle(store, d / "published", KeyRing(d / "keys"), now=datetime.now(UTC))
    finally:
        store.close()
    snap = StudioSnapshot(d / "published", d / "keys", prompts_root=PROMPTS_ROOT, audit=lambda *row: None)
    assert snap.index is not None and not snap.index.dropped, "the seeded bundle did not load"
    return snap
