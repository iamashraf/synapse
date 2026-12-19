"""Release the seed agent definitions (seed/sample-bank/studio/agent/*.json at the repo root) through the studio's own lifecycle.

An overlay is a folder <root>/<kind>/<name>.json of any kind (tool, guardrail, policy, template, agent, flow, binding),
released in that order with the same sequence; a body is the draft body as the studio parses it. A binding body may omit
"version": it then names the active version of its flow. `--root DIR` releases such a folder, `--stdin` reads
{"<kind>": {"<name>": body}} instead. A file <kind>/<name>.draft.json (key "drafts": {"<kind>": {"<name>": body}}) is a
draft only: it is created after everything else is live and never submitted; a name that has a draft or any version is left alone. A non-agent kind needs no approval: step-up is a route rule, not an op rule.

Usage: python -m synapse.studio.seed [--root DIR | --stdin]  (STUDIO_DB, AUDIT_DIR and AUDIT_KEY_DIR as for the studio service; STUDIO_PUBLISHED and
STUDIO_BUNDLE_KEYS to publish the bundle). It runs the real ops in order, as a shell actor: draft, submit, gate, impact
seen, promote to test, activate. The draft write and the impact-seen record go to the store directly; every other step is an
op and writes its own audit rows. A definition whose active version already holds the same
body is left alone, so a second run changes nothing.

A running studio service is the only writer of its audit chain. Then this command only leaves a request next to STUDIO_DB:
the service releases the seed, studio-assistant runs each model eval, and the command waits for the result."""
import argparse
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path

from pydantic import ValidationError

from synapse.audit.chain import AuditLocked, Chain
from synapse.audit.keys import KeyRing
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import version_sha
from synapse.studio.blocks.sensitivity import SensitivityDef
from synapse.studio.bundle import _MODELS
from synapse.studio.ops import Actor, Studio
from synapse.evals.cases import team_names

PLATFORM_ROOT = Path(__file__).resolve().parents[2] / "seed" / "platform"
SEED_ROOT = Path(__file__).resolve().parents[2] / "seed" / "sample-bank" / "studio"
SEED_ACTOR = Actor("seed", "owner", "shell", None)
KIND_ORDER = ("tool", "guardrail", "policy", "template", "agent", "flow", "binding")
EVAL_WAIT_S = 900.0  # per agent; a run is minutes
PICKUP_S = 30.0
REQUEST, RESULT = "seed.request", "seed.result"  # in STUDIO_DB's folder


def seed_bodies(root: Path = SEED_ROOT) -> dict[str, dict]:
    """Each seed definition, parsed as the studio parses a draft. No seed folder is an error, never "nothing to seed"."""
    files = sorted((root / "agent").glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no seed definitions under {root / 'agent'}")
    return {p.stem: AgentDef.model_validate_json(p.read_text()).model_dump(mode="json") for p in files}


def parse_body(kind: str, name: str, raw: dict) -> dict:
    """A body as the studio parses a draft of this kind. A flow and a binding are plain data: the validator at submit checks them."""
    if kind not in KIND_ORDER:
        raise ValueError(f"{kind}/{name}: unknown kind")
    if kind not in _MODELS:
        if not isinstance(raw, dict):
            raise ValueError(f"{kind}/{name}: the body must be an object")
        return raw
    try:
        return _MODELS[kind].model_validate(raw).model_dump(mode="json")
    except ValidationError as e:
        err = e.errors()[0]
        raise ValueError(f"{kind}/{name}: {'.'.join(str(p) for p in err['loc'])}: {err['msg']}") from None


def overlay_bodies(root: Path) -> dict[str, dict[str, dict]]:
    """<root>/<kind>/<name>.json for every kind, each parsed. No definition at all is an error."""
    out: dict[str, dict[str, dict]] = {}
    for kind in KIND_ORDER:
        for p in sorted((root / kind).glob("*.json")):
            if p.name.endswith(".draft.json"):
                name = p.name[: -len(".draft.json")]
                out.setdefault("drafts", {}).setdefault(kind, {})[name] = parse_body(kind, name, json.loads(p.read_text()))
            else:
                out.setdefault(kind, {})[p.stem] = parse_body(kind, p.stem, json.loads(p.read_text()))
    if not out:
        raise FileNotFoundError(f"no definitions under {root}")
    return out


def _stage(studio: Studio, name: str, body: dict, actor: Actor, kind: str, force: bool = False):
    """Draft, submit and run the deterministic gate: (version, gate), or None when the active version already holds this body.
    An active version that someone else made (a console release) is left alone, with a warning, unless `force`.
    A latest candidate with this body (its gate failed or lapsed on an earlier run) is gated again, not drafted twice."""
    store = studio.store
    cur = store.active_version(kind, name)
    if cur is not None and cur.sha256 == version_sha(body, cur.locks):
        g = store.get_gate(kind, name, cur.version)
        a = studio.activeset()  # a gate from another catalogue, floor or packs is stale: released again, so the model judges the new text
        fresh = g and (g.catalogue_sha256, g.floor_sha256, g.packs_sha256) == (a.catalogue_sha256, a.floor_sha256, a.packs_sha256)
        if kind != "agent" or not studio.agent_eval or not body.get("scenarios") or (g and g.report.get("model_eval") == "passed" and fresh):
            return None
    if cur is not None and actor.user == SEED_ACTOR.user and cur.created_by != actor.user and not force:
        logging.getLogger("synapse.studio").warning("seed: %s/%s skipped: its active version %s was made by %s, not by the seed "
                                                    "(--force replaces it)", kind, name, cur.version, cur.created_by)
        return None
    held = studio.waiting_version(kind, name, body)  # not only the latest: a candidate with this body can sit under later ones
    if held is not None:
        v = store.get_version(kind, name, held)
    else:
        d = store.get_draft(kind, name)
        if d is not None and actor.user == SEED_ACTOR.user and any(e != actor.user for e in d.editors) and not force:
            logging.getLogger("synapse.studio").warning("seed: %s/%s skipped: its draft is being edited by %s "
                                                        "(--force replaces it)", kind, name, ", ".join(d.editors))
            return None
        if d is None:
            d = store.create_draft(kind, name, body, actor=actor.user, reopen=cur is not None)
        else:
            d = store.put_draft(kind, name, body, expected_rev=d.rev, actor=actor.user)
        v = studio.submit(kind, name, expected_rev=d.rev, subject=actor)
    g = store.get_gate(kind, name, v.version)
    if g is not None and g.version_sha == v.sha256 and g.status in ("queued", "running", "passed"):
        return v, g  # run_gate would reset the claim: a running eval is claimed twice, a passed one paid for again
    return v, studio.run_gate(kind, name, v.version, subject=actor)


def _go_live(studio: Studio, name: str, v, actor: Actor, kind: str) -> str:
    if kind == "agent":  # only an agent's activation asks for the impact to be seen
        studio.store.record_impact_seen(kind, name, v.version, actor.user)
    studio.promote_test(kind, name, v.version, sha=v.sha256, subject=actor)
    studio.activate(kind, name, v.version, sha=v.sha256, subject=actor)
    return v.version


def release(studio: Studio, name: str, body: dict, actor: Actor = SEED_ACTOR, clients=None,
            wait=None, kind: str = "agent", force: bool = False) -> str | None:
    """The version this run made live; None when the active version already holds this body."""
    staged = _stage(studio, name, body, actor, kind, force)
    if staged is None:
        return None
    v, gate = staged
    if gate.status == "queued" and wait:
        gate = wait(studio, name, v.version)
    elif gate.status == "queued":  # no service runs, so no worker polls: the eval runs here
        _evaluate(studio, actor, clients)
        gate = studio.store.get_gate(kind, name, v.version)
    if gate.status != "passed":
        raise RuntimeError(f"seed {name}: the gate failed")
    return _go_live(studio, name, v, actor, kind)


def seed_sensitivity(studio: Studio, root: Path = PLATFORM_ROOT, actor: Actor = SEED_ACTOR) -> list[str | None]:
    """The caller-data policy versions in seed/platform/sensitivity/ released in file order (v001 the default, v002 with the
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
            results = agent_eval.run_scenarios(job["name"], job["record"], retries=agent_eval.UNGRADED_RETRIES,
                                               menus=job["menus"], **(clients or agent_eval._clients)())
        except Exception:
            studio.finish_eval(job["name"], job["version"], None, subject=actor)
            raise
        if any(t.get("ungraded") for ts in results.values() for t in ts):  # no verdict: an error to run again, as the service reports it
            studio.finish_eval(job["name"], job["version"], None, reason="The model was unavailable for some trials.", subject=actor)
            continue
        studio.finish_eval(job["name"], job["version"], results, subject=actor)


def _waves(agents: dict[str, dict]) -> list[dict[str, dict]]:
    """The agents in release waves: one goes in the first wave after every agent of this set that its scenarios' teams rows
    name, since the draft check and the gate rebuild a teams menu from the active agents only. A name outside the set is
    taken as live already. Agents still waiting (a cycle) go last, and the draft check refuses them."""
    needs = {n: {t for x in [*b.get("scenarios", []), *b.get("red_team", [])] for t in team_names(x.get("system_extra") or "")}
             & set(agents) for n, b in agents.items()}
    waves, done = [], set()
    while left := [n for n in agents if n not in done]:
        wave = [n for n in left if needs[n] <= done] or left
        waves.append({n: agents[n] for n in wave})
        done.update(wave)
    return waves


def seed(studio: Studio, root: Path = SEED_ROOT, actor: Actor = SEED_ACTOR, clients=None,
         wait=None, force: bool = False) -> dict[str, str | None]:
    return {name: release(studio, name, body, actor, clients, wait, force=force)
            for wave in _waves(seed_bodies(root)) for name, body in wave.items()}


def _drafts(studio: Studio, bodies: dict, actor: Actor, out: dict) -> None:
    for kind in KIND_ORDER:  # after every release, so a draft's tools are live
        for name, raw in bodies.get("drafts", {}).get(kind, {}).items():
            body = parse_body(kind, name, raw)
            key = f"{kind}/{name}" if kind != "agent" else name
            if studio.store.get_draft(kind, name) or studio.store.latest_version(kind, name):
                out[key] = None
                continue
            studio.store.create_draft(kind, name, body, actor=actor.user)
            out[key] = "draft"


def seed_overlay(studio: Studio, bodies: dict[str, dict[str, dict]], actor: Actor = SEED_ACTOR, clients=None,
                 wait=None, force: bool = False) -> dict[str, str | None]:
    """Release every body in kind order. Keys: the name for an agent, kind/name for the rest. A failure names the object."""
    out: dict[str, str | None] = {}
    for kind in KIND_ORDER:
        raws = bodies.get(kind, {})
        for name, raw in ({n: raws[n] for w in _waves(raws) for n in w} if kind == "agent" else raws).items():
            body = parse_body(kind, name, raw)
            if kind == "binding" and "version" not in body:  # the flow released just before
                live = studio.store.active_version("flow", body.get("flow", ""))
                body = {**body, **({"version": live.version} if live else {})}
            try:
                v = release(studio, name, body, actor, clients, wait, kind, force)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"{kind}/{name}: {getattr(e, 'issues', None) or e}") from e
            out[name if kind == "agent" else f"{kind}/{name}"] = v
    _drafts(studio, bodies, actor, out)
    return out


GATE_RETRIES = 1  # an eval that errored (not one that judged a scenario failed) is queued once more


def _flow_agents(body: dict) -> set[str]:
    return {st["agent"] for st in body.get("steps", {}).values() if isinstance(st, dict) and st.get("agent")}


def seed_batch(studio: Studio, bodies: dict[str, dict[str, dict]], actor: Actor = SEED_ACTOR, clients=None, wait=None,
               workers: int | None = None, force: bool = False) -> dict[str, str | None]:
    """The objects of seed_overlay in phases, so the model evals overlap: (a) tools, guardrails, policies and templates live;
    (b) every agent's gate queued without waiting; (c) all gates waited on together, an errored eval queued once more;
    (d) the agents that passed live; (b) to (d) run once per wave of _waves (teams rows name agents of an earlier wave). Then flows, bindings and drafts. A failure is collected and never stops the rest: a flow
    or binding that needs a failed object is skipped. It raises at the end listing each failure. A rerun resumes: what is live
    or passed is skipped, a failed candidate is gated again. `workers == 1` keeps the serial order of seed_overlay."""
    if workers == 1:
        return seed_overlay(studio, bodies, actor, clients, wait, force)
    parsed = {k: {n: parse_body(k, n, b) for n, b in bodies.get(k, {}).items()} for k in KIND_ORDER}
    out: dict[str, str | None] = {}
    failed: dict[str, str] = {}
    key = lambda kind, name: name if kind == "agent" else f"{kind}/{name}"

    def attempt(kind: str, name: str, fn) -> None:
        try:
            out[key(kind, name)] = fn()
        except Exception as e:  # noqa: BLE001
            failed[key(kind, name)] = str(getattr(e, "issues", None) or e)

    for kind in ("tool", "guardrail", "policy", "template"):
        for name, body in parsed[kind].items():
            attempt(kind, name, lambda: release(studio, name, body, actor, clients, wait, kind, force))
    for wave in _waves(parsed["agent"]):  # (b) to (d) per wave: a teams menu is checked against the agents already live
        queued: dict[str, tuple] = {}
        for name, body in wave.items():
            def stage() -> str | None:
                if (staged := _stage(studio, name, body, actor, "agent", force)) is None:
                    return None
                queued[name] = staged
                return "queued"
            attempt("agent", name, stage)
        if queued and wait is None:  # no service runs: evaluate here
            _evaluate(studio, actor, clients)
        for name, (v, gate) in queued.items():
            def settle() -> str:
                g = gate
                for left in range(GATE_RETRIES, -1, -1):
                    if g.status == "queued":
                        g = wait(studio, name, v.version) if wait else studio.store.get_gate("agent", name, v.version)
                    if g.status == "passed" or left == 0 or g.report.get("model_eval") != "error":
                        break
                    g = studio.run_gate("agent", name, v.version, subject=actor)
                    if g.status == "queued" and wait is None:
                        _evaluate(studio, actor, clients)
                        g = studio.store.get_gate("agent", name, v.version)
                if g.status != "passed":
                    raise RuntimeError(f"seed {name}: the gate failed ({g.report.get('model_eval') or g.status})")
                return _go_live(studio, name, v, actor, "agent")
            attempt("agent", name, settle)
    for kind in ("flow", "binding"):
        for name, body in parsed[kind].items():
            if kind == "flow" and (bad := sorted(_flow_agents(body) & set(failed))):
                failed[key(kind, name)] = f"skipped: agent {', '.join(bad)} is not live"
                continue
            if kind == "binding":
                if (f := key("flow", body.get("flow", ""))) in failed:
                    failed[key(kind, name)] = f"skipped: {f} is not live"
                    continue
                if "version" not in body and (live := studio.store.active_version("flow", body.get("flow", ""))):
                    body = {**body, "version": live.version}
            attempt(kind, name, lambda: release(studio, name, body, actor, clients, wait, kind, force))
    _drafts(studio, bodies, actor, out)
    if failed:
        raise RuntimeError(f"seed: {len(failed)} not live, {len(out)} done: " + "; ".join(f"{k}: {v}" for k, v in failed.items()))
    return out


def _seed_all(studio: Studio, bodies: dict | None, wait=None, workers: int | None = None,
              force: bool = False) -> dict[str, str | None]:
    """The caller-data policy first (a tool or agent may name its classes), then the agents or the overlay."""
    sens = ", ".join(v or "unchanged" for v in seed_sensitivity(studio))
    versions = seed(studio, wait=wait, force=force) if bodies is None else seed_batch(studio, bodies, wait=wait, workers=workers, force=force)
    return {**versions, "sensitivity": sens}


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
                bodies, workers = json.loads(text).get("bodies"), json.loads(text).get("workers")
                out = {"id": rid, "versions": _seed_all(studio, bodies, wait=wait_gate, workers=workers, force=bool(json.loads(text).get("force")))}
            except Exception as e:  # noqa: BLE001  the command reports it
                log.exception("seed request failed")
                out = {"id": rid, "error": str(e)}
            _write(folder / RESULT, out)
        except FileNotFoundError:
            continue
        except Exception:  # noqa: BLE001  a bad file or a full disk must not end the thread
            log.exception("seed request unreadable or result not written")


def request(folder: Path, *, pickup_s: float = PICKUP_S, poll_s: float = 0.2, bodies: dict | None = None,
            workers: int | None = None, force: bool = False) -> int:
    """The command's side: leave a request for the running service and wait for its result. `bodies` ride in the request;
    without them the service releases its own SEED_ROOT agents."""
    rid = uuid.uuid4().hex
    _write(folder / REQUEST, {"id": rid, **({} if bodies is None else {"bodies": bodies}), **({} if workers is None else {"workers": workers}),
                          **({"force": True} if force else {})})
    start = time.monotonic()
    agents = len(seed_bodies()) if bodies is None else len(bodies.get("agent", {}))
    others = 0 if bodies is None else sum(len(v) for k, v in bodies.items() if k != "agent")  # "drafts" counts its kinds: cheap
    total = EVAL_WAIT_S * agents + 10 * others + 60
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


def main(env=os.environ, argv=(), stdin=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m synapse.studio.seed")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--root", type=Path, help="release an overlay folder <kind>/<name>.json instead of SEED_ROOT")
    src.add_argument("--stdin", action="store_true", help='read {"<kind>": {"<name>": body}} from stdin')
    ap.add_argument("--force", action="store_true", help="also replace an active version someone else released")
    args = ap.parse_args(argv)
    bodies = None
    if args.stdin:
        raw = json.load(stdin or sys.stdin)
        bodies = {k: {n: parse_body(k, n, b) for n, b in v.items()} for k, v in raw.items() if k != "drafts"}
        if raw.get("drafts"):
            bodies["drafts"] = {k: {n: parse_body(k, n, b) for n, b in v.items()} for k, v in raw["drafts"].items()}
    elif args.root:
        bodies = overlay_bodies(args.root)
    workers = int(env["SEED_WORKERS"]) if env.get("SEED_WORKERS", "").isdigit() else None  # 1: serial, for debugging
    from synapse.studio.service import _chain, make_publisher, make_studio, studio_db
    from synapse.studio.store import Store
    if env.get("AUDIT_DIR") and env.get("AUDIT_KEY_DIR"):
        probe = Chain("studio", Path(env["AUDIT_DIR"]), KeyRing(Path(env["AUDIT_KEY_DIR"])))
        try:
            probe.open()
        except AuditLocked:
            return request(studio_db(env).parent, bodies=bodies, workers=workers, force=args.force)
        probe.close()
    store = Store(studio_db(env))
    publisher = make_publisher(store, env)
    studio = make_studio(store, _chain(env), env, publisher)
    _report(_seed_all(studio, bodies, workers=workers, force=args.force))
    return 0


if __name__ == "__main__":
    sys.exit(main(argv=sys.argv[1:]))
