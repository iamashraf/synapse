"""Release the seed agent definitions (seed/studio/agent/*.json at the repo root) through the studio's own lifecycle.

Usage: python -m synapse.studio.seed  (STUDIO_DB, AUDIT_DIR and AUDIT_KEY_DIR as for the studio service; STUDIO_PUBLISHED and
STUDIO_BUNDLE_KEYS to publish the bundle). It runs the real ops in order, as a shell actor: draft, submit, gate, impact
seen, promote to test, activate. It never writes a row itself. A definition whose active version already holds the same
body is left alone, so a second run changes nothing.

A running studio service is the only writer of its audit chain. Then this command only leaves a request next to STUDIO_DB:
the service releases the seed, studio-assistant runs each model eval, and the command waits for the result."""
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path

from synapse.audit.chain import AuditLocked, Chain
from synapse.audit.keys import KeyRing
from synapse.studio import bundle
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import version_sha
from synapse.studio.blocks.sensitivity import SensitivityDef
from synapse.studio.ops import Actor, Studio

SEED_ROOT = Path(__file__).resolve().parents[2] / "seed" / "studio"
SEED_ACTOR = Actor("seed", "owner", "shell", None)
EVAL_WAIT_S = 900.0  # per agent; a run is minutes
PICKUP_S = 30.0
REQUEST, RESULT = "seed.request", "seed.result"  # in STUDIO_DB's folder


def seed_bodies(root: Path = SEED_ROOT) -> dict[str, dict]:
    """Each seed definition, parsed as the studio parses a draft. No seed folder is an error, never "nothing to seed"."""
    files = sorted((root / "agent").glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no seed definitions under {root / 'agent'}")
    return {p.stem: AgentDef.model_validate_json(p.read_text()).model_dump(mode="json") for p in files}


def release(studio: Studio, name: str, body: dict, actor: Actor = SEED_ACTOR, clients=None,
            wait=None) -> str | None:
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
    if gate.status == "queued" and wait:
        gate = wait(studio, name, v.version)
    elif gate.status == "queued":  # no service runs, so no worker polls: the eval runs here
        _evaluate(studio, actor, clients)
        gate = store.get_gate("agent", name, v.version)
    if gate.status != "passed":
        raise RuntimeError(f"seed {name}: the gate failed")
    store.record_impact_seen("agent", name, v.version, actor.user)
    studio.promote_test("agent", name, v.version, sha=v.sha256, subject=actor)
    studio.activate("agent", name, v.version, sha=v.sha256, subject=actor)
    return v.version


def seed_sensitivity(studio: Studio, root: Path = SEED_ROOT, actor: Actor = SEED_ACTOR) -> list[str | None]:
    """The caller-data policy versions in seed/studio/sensitivity/ released in file order (v001 the default, v002 with the
    order number), each through the same ops. None for a body some version already holds, so a second run never goes back."""
    files = sorted((root / "sensitivity").glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no seed policy under {root / 'sensitivity'}")
    store, out = studio.store, []
    for f in files:
        body = SensitivityDef.model_validate_json(f.read_text()).model_dump(mode="json")
        held = store.list_versions("sensitivity", body["name"], after=None, limit=200).items
        if any(v.sha256 == version_sha(body, v.locks) for v in held):
            out.append(None)
            continue
        cur = store.active_version("sensitivity", body["name"])
        d = store.get_draft("sensitivity", body["name"])
        if d is None:
            d = store.create_draft("sensitivity", body["name"], body, actor=actor.user, reopen=cur is not None)
        else:
            d = store.put_draft("sensitivity", body["name"], body, expected_rev=d.rev, actor=actor.user)
        v = studio.submit("sensitivity", body["name"], expected_rev=d.rev, subject=actor)
        if studio.run_gate("sensitivity", body["name"], v.version, subject=actor).status != "passed":
            raise RuntimeError("seed sensitivity: the gate failed")
        store.record_impact_seen("sensitivity", body["name"], v.version, actor.user)
        studio.promote_test("sensitivity", body["name"], v.version, sha=v.sha256, subject=actor)
        studio.activate("sensitivity", body["name"], v.version, sha=v.sha256, subject=actor)
        out.append(v.version)
    return out


def wait_gate(studio: Studio, name: str, version: str, *, timeout_s: float = EVAL_WAIT_S, sleep=time.sleep,
              clock=time.monotonic):
    """The gate once studio-assistant has finished it. It never claims the job."""
    end = clock() + timeout_s
    while (gate := studio.store.get_gate("agent", name, version)).status in ("queued", "running"):
        if clock() >= end:
            raise RuntimeError(f"seed {name}: the model eval is still {gate.status} after {timeout_s:.0f} s: "
                               "check that studio-assistant is running and its model login works, then seed again")
        sleep(2.0)
    return gate


def _evaluate(studio: Studio, actor: Actor, clients) -> None:
    from synapse.studio import agent_eval  # lazy: it needs the worker's modules
    while job := studio.claim_eval(subject=actor):
        try:
            results = agent_eval.run_scenarios(job["name"], job["record"], **(clients or agent_eval._clients)())
        except Exception:
            studio.finish_eval(job["name"], job["version"], None, subject=actor)
            raise
        studio.finish_eval(job["name"], job["version"], results, subject=actor)


def seed(studio: Studio, root: Path = SEED_ROOT, actor: Actor = SEED_ACTOR, clients=None,
         wait=None) -> dict[str, str | None]:
    return {name: release(studio, name, body, actor, clients, wait) for name, body in seed_bodies(root).items()}


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def serve(studio: Studio, folder: Path, stop: threading.Event, tick_s: float = 1.0) -> None:
    """The service's side: take one request at a time and release the seed on the service's own studio. A request is
    removed before it runs, so a restart never seeds again over later console edits."""
    log = logging.getLogger("synapse.studio")
    while not stop.wait(tick_s):
        try:
            text = (folder / REQUEST).read_text()
            (folder / REQUEST).unlink()
            rid = json.loads(text)["id"]
            try:
                out = {"id": rid, "versions": {**seed(studio, wait=wait_gate), "sensitivity": ", ".join(v or "unchanged" for v in seed_sensitivity(studio))}}
            except Exception as e:  # noqa: BLE001  the command reports it
                log.exception("seed request failed")
                out = {"id": rid, "error": str(e)}
            _write(folder / RESULT, out)
        except FileNotFoundError:
            continue
        except Exception:  # noqa: BLE001  a bad file or a full disk must not end the thread
            log.exception("seed request unreadable or result not written")


def request(folder: Path, *, pickup_s: float = PICKUP_S, poll_s: float = 0.2) -> int:
    """The command's side: leave a request for the running service and wait for its result."""
    rid = uuid.uuid4().hex
    _write(folder / REQUEST, {"id": rid})
    start = time.monotonic()
    total = EVAL_WAIT_S * len(seed_bodies()) + 60
    while time.monotonic() - start < total:
        try:
            got = json.loads((folder / RESULT).read_text())
        except FileNotFoundError:
            got = {}
        if got.get("id") == rid:
            if "error" in got:
                print(got["error"], file=sys.stderr)
                return 1
            _report(got["versions"])
            return 0
        if (folder / REQUEST).exists() and time.monotonic() - start >= pickup_s:
            (folder / REQUEST).unlink(missing_ok=True)
            print("seed: no running studio service took the request: recreate studio on this image", file=sys.stderr)
            return 1
        time.sleep(poll_s)
    print(f"seed: no result after {total:.0f} s: see the studio logs", file=sys.stderr)
    return 1


def _report(versions: dict[str, str | None]) -> None:
    for name, v in versions.items():
        print(f"{name}: {v or 'unchanged'}")


def main(env=os.environ) -> int:
    from synapse.studio.audit import StudioAudit
    from synapse.studio.models import switches
    from synapse.studio.service import _chain, make_publisher, make_validators
    from synapse.studio.store import Store
    if env.get("AUDIT_DIR") and env.get("AUDIT_KEY_DIR"):
        probe = Chain("studio", Path(env["AUDIT_DIR"]), KeyRing(Path(env["AUDIT_KEY_DIR"])))
        try:
            probe.open()
        except AuditLocked:
            return request(Path(env.get("STUDIO_DB", "/data/studio.db")).parent)
        probe.close()
    store = Store(Path(env.get("STUDIO_DB", "/data/studio.db")))
    publisher = make_publisher(store, env)
    studio = Studio(store, StudioAudit(_chain(env)), make_validators(store),
                    lambda: bundle.store_activeset(store), on_change=publisher.run if publisher else None,
                    **switches(env))
    _report({**seed(studio), "sensitivity": ", ".join(v or "unchanged" for v in seed_sensitivity(studio))})
    return 0


if __name__ == "__main__":
    sys.exit(main())
