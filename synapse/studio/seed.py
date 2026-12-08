"""Release the seed agent definitions (seed/studio/agent/*.json at the repo root) through the studio's own lifecycle.

Usage: python -m synapse.studio.seed  (STUDIO_DB, AUDIT_DIR and AUDIT_KEY_DIR as for the studio service; STUDIO_PUBLISHED and
STUDIO_BUNDLE_KEYS to publish the bundle). It runs the real ops in order, as a shell actor: draft, submit, gate, impact
seen, promote to test, activate. It never writes a row itself. A definition whose active version already holds the same
body is left alone, so a second run changes nothing."""
import os
import sys
from pathlib import Path

from synapse.studio import bundle
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import version_sha
from synapse.studio.ops import Actor, Studio

SEED_ROOT = Path(__file__).resolve().parents[2] / "seed" / "studio"
SEED_ACTOR = Actor("seed", "owner", "shell", None)


def seed_bodies(root: Path = SEED_ROOT) -> dict[str, dict]:
    """Each seed definition, parsed as the studio parses a draft. No seed folder is an error, never "nothing to seed"."""
    files = sorted((root / "agent").glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no seed definitions under {root / 'agent'}")
    return {p.stem: AgentDef.model_validate_json(p.read_text()).model_dump(mode="json") for p in files}


def release(studio: Studio, name: str, body: dict, actor: Actor = SEED_ACTOR, clients=None) -> str | None:
    """The version this run made live; None when the active version already holds this body."""
    store = studio.store
    cur = store.active_version("agent", name)
    if cur is not None and cur.sha256 == version_sha(body, cur.locks):
        g = store.get_gate("agent", name, cur.version)
        if not studio.agent_eval or not body.get("scenarios") or (g and g.report.get("model_eval") == "passed"):
            return None
    d = store.get_draft("agent", name)
    if d is None:
        d = store.create_draft("agent", name, body, actor=actor.user, reopen=cur is not None)
    else:
        d = store.put_draft("agent", name, body, expected_rev=d.rev, actor=actor.user)
    v = studio.submit("agent", name, expected_rev=d.rev, subject=actor)
    gate = studio.run_gate("agent", name, v.version, subject=actor)
    if gate.status == "queued":  # no worker polls a shell seed: the eval runs here
        _evaluate(studio, actor, clients)
        gate = store.get_gate("agent", name, v.version)
    if gate.status != "passed":
        raise RuntimeError(f"seed {name}: the gate failed")
    store.record_impact_seen("agent", name, v.version, actor.user)
    studio.promote_test("agent", name, v.version, sha=v.sha256, subject=actor)
    studio.activate("agent", name, v.version, sha=v.sha256, subject=actor)
    return v.version


def _evaluate(studio: Studio, actor: Actor, clients) -> None:
    from synapse.studio import agent_eval  # lazy: it needs the worker's modules
    while job := studio.claim_eval(subject=actor):
        results = agent_eval.run_scenarios(job["name"], job["record"], **(clients or agent_eval._clients)())
        studio.finish_eval(job["name"], job["version"], results, subject=actor)


def seed(studio: Studio, root: Path = SEED_ROOT, actor: Actor = SEED_ACTOR, clients=None) -> dict[str, str | None]:
    return {name: release(studio, name, body, actor, clients) for name, body in seed_bodies(root).items()}


def main(env=os.environ) -> int:
    from synapse.studio.audit import StudioAudit
    from synapse.studio.service import _chain, make_publisher, make_validators
    from synapse.studio.store import Store
    store = Store(Path(env.get("STUDIO_DB", "/data/studio.db")))
    publisher = make_publisher(store, env)
    studio = Studio(store, StudioAudit(_chain(env)), make_validators(store), lambda: frozenset(),
                    lambda: bundle.store_activeset(store), owner_os_user=env.get("STUDIO_OWNER_OS_USER") or None,
                    on_change=publisher.run if publisher else None,
                    agent_eval=env.get("STUDIO_AGENT_EVAL") == "1")
    for name, v in seed(studio).items():
        print(f"{name}: {v or 'unchanged'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
