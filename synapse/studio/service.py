"""The studio HTTP service: the route table of routes.py on a real store, audit chain and job queue.

Staff routes take the staff identity from X-Synapse-Staff, trusted only from the mTLS peer `staff-gateway` (the console gateway,
synapse/console/studio_api.py). The assistant tools judge the admin by the role the gateway last asserted for them. The machine routes
(health, jobs, the worker's port) are authenticated by the mTLS peer identity, or on plain http (`with_token`) by a bearer
token whose file STUDIO_SERVICE_TOKEN_FILE names (its identity is studio-assistant); a second token, STUDIO_GATEWAY_TOKEN_FILE,
is the console's and maps to staff-gateway only."""
import hmac
import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from pydantic import ValidationError

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing
from synapse.flow import lines
from synapse.flow.gate import graph_engine_off_text, graph_engine_on
from synapse.flow.model import graph_only
from synapse.providers.secrets import read_secret_file
from synapse.studio import bundle, routes
from synapse.studio.activeset import ActiveSet
from synapse.studio.api.assistant import AssistantServices
from synapse.studio.api.staff import GATEWAY, GatewayStaff, StaffContext
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.worker import LocalPort
from synapse.studio.audit import StudioAudit
from synapse.evals.cases import split_system_extra
from synapse.studio.blocks.agent import AgentDef, Directory, team_menus, title_menu_issues, validate_agent
from synapse.studio.blocks import flow as flow_block
from synapse.studio.blocks.common import BlockIssue
from synapse.studio.blocks.guardrail import GuardrailDef, validate_guardrail
from synapse.studio.blocks.policy import PolicyDef, validate_policy_def
from synapse.studio.blocks.sensitivity import SensitivityDef, tool_issues, validate_sensitivity
from synapse.studio.blocks.template import TemplateDef, validate_template
from synapse.studio.blocks.tool import ToolDef, validate_tool
from synapse.studio.jobs import JobStore
from synapse.studio.models import switches
from synapse.studio.ops import Studio
from synapse.studio.store import Store

WORKER = "studio-assistant"
log = logging.getLogger(__name__)


def _validator(model, check, arg=None):
    def run(body: dict, active: ActiveSet) -> list[BlockIssue]:
        try:
            m = model.model_validate(body)
        except ValidationError as e:
            return [BlockIssue("schema", ".".join(str(p) for p in x["loc"])[:40], x["msg"][:80]) for x in e.errors()[:10]]
        return list(check(m) if arg is None else check(m, arg(active)))
    return run


def _flow(body: dict, active: ActiveSet, flows=None) -> list[BlockIssue]:
    """The draft check, and a graph-only flow is refused while the graph engine is off: submit, bind and publish use this.
    `flows` resolves call targets; the bundle and binding checks pass none and check call steps within the flow only."""
    doc, issues = flow_block.check(body, active, flows)
    if doc is not None and graph_only(doc) and not graph_engine_on():  # set, when and call run on the graph engine only (as flows/ publish)
        issues.append(BlockIssue("graph_engine_off", "", graph_engine_off_text()))
    return issues


def make_draft_checks(store: Store) -> dict:
    """What a proposal and its accept are checked with: a draft is not run, so the engine rule waits for submit, as on the
    canvas. Call targets resolve against the studio's active flows, then flows/."""
    return {"flow": lambda body, active: flow_block.check(body, active, flow_block.targets(store))[1]}


def _binding(store: Store) -> Callable[[dict, ActiveSet], list[BlockIssue]]:
    """A binding body is one entrypoints line: `line` plus the fields of flow.lines.Line. It may name only a flow version
    the studio holds as active or retired (the rule lines.bind applies to the registry)."""
    def run(body: dict, active: ActiveSet) -> list[BlockIssue]:
        rest = {k: v for k, v in body.items() if k != "line"}
        try:
            lines._check(lines.Entrypoints(lines={body.get("line"): lines.Line.model_validate(rest)}))
        except (ValidationError, ValueError, TypeError):
            return [BlockIssue("schema", "", "does not match the binding shape")]
        v = store.get_version("flow", rest["flow"], rest["version"])
        if v is None:
            return [BlockIssue("flow_unknown", "flow", "no such flow version")]
        if v.state not in lines.BINDABLE:
            return [BlockIssue("flow_not_bindable", "version", "only an active or retired flow version can be bound")]
        if _flow(v.body, active):  # a retired version is not exempt: bound, it serves, and the reader would drop its line
            return [BlockIssue("flow_invalid", "version", "the flow version does not pass the check against the active set")]
        # one line per number across the active bindings (the bundle's rule), so activate refuses what the reader would drop
        held = {lines.norm(o.body["number"]) for o in store.all_active() if o.kind == "binding" and not o.regate
                and o.name != body["line"] and isinstance(o.body, dict) and isinstance(o.body.get("number"), str)}
        if rest.get("number") and lines.norm(rest["number"]) in held:
            return [BlockIssue("number_clash", "number", "another active line has this number")]
        return []
    return run


def make_validators(store: Store) -> dict:
    return {**VALIDATORS, "flow": lambda body, active: _flow(body, active, flow_block.targets(store)), "binding": _binding(store)}


def _runtime_text_only(a: AgentDef, d: Directory) -> list[BlockIssue]:
    """A draft check only, as the gate refuses the same text: a scenario's system_extra holds what the worker's code adds and
    nothing else, a teams menu only rows naming active agents. Not in validate_agent, which also checks live versions: one made
    before this check would drop from the set."""
    found, menus = [], team_menus(d.agents)
    for kind, tests in (("scenarios", a.scenarios), ("red_team", a.red_team)):
        for i, t in enumerate(tests):
            try:
                if t.system_extra:
                    split_system_extra(t.system_extra, t.id, menus)
            except ValueError:
                found.append(BlockIssue("scenario_system_extra", f"{kind}[{i}].system_extra",
                                        "system_extra may hold only the call system's own notes (verification, cards, teams)"))
    return found


VALIDATORS = {"tool": _validator(ToolDef, lambda td, a: [*validate_tool(td, new=True), *tool_issues(td, a)], lambda a: a), "guardrail": _validator(GuardrailDef, validate_guardrail),
              "policy": _validator(PolicyDef, validate_policy_def),
              "sensitivity": _validator(SensitivityDef, validate_sensitivity, lambda a: a),
              "agent": _validator(AgentDef, lambda a, d: [*validate_agent(a, d), *title_menu_issues(a), *_runtime_text_only(a, d)], lambda a: a.directory()),
              "template": _validator(TemplateDef, validate_template, lambda a: a.to_flow_catalogue()), "flow": _flow}


class TokenPeer:
    """Pure ASGI. A request with no mTLS peer and a valid bearer token gets that token's identity: the worker token is
    studio-assistant, the gateway token (the console's, plain http) is staff-gateway. Any other request keeps no peer, and the
    decider answers 401."""

    def __init__(self, app, token: str, gateway_token: str | None = None):
        if gateway_token is not None and hmac.compare_digest(token.encode(), gateway_token.encode()):
            raise ValueError("the worker token and the gateway token must differ")
        self.app, self._tokens = app, [(token.encode(), WORKER)] + ([(gateway_token.encode(), GATEWAY)] if gateway_token else [])

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            state = scope.setdefault("state", {})
            if state.get("peer") is None:
                auth = dict(scope["headers"]).get(b"authorization", b"")
                scheme, _, presented = auth.partition(b" ")
                if scheme == b"Bearer" and presented:
                    for token, peer in self._tokens:  # every token is compared, so the time does not say which matched
                        if hmac.compare_digest(presented, token):
                            state["peer"] = peer
        await self.app(scope, receive, send)


def tls_policy() -> dict[str, frozenset[str]]:
    """Which peer may call which route, from the route table: staff routes only from the gateway, the queue and the worker's
    routes only from studio-assistant, health from any CA-issued identity."""
    return {f"{r.method} {r.path}": frozenset({"*"} if r.action == "health.read" else {WORKER} if r.principal == "machine" else {GATEWAY})
            for r in routes.ROUTES}


def _chain(env) -> Chain:
    key_dir, audit_dir = env.get("AUDIT_KEY_DIR"), env.get("AUDIT_DIR")
    if not (key_dir and audit_dir):
        raise ValueError("AUDIT_DIR and AUDIT_KEY_DIR are required: the studio does not run without its audit chain")
    chain = Chain("studio", Path(audit_dir), KeyRing(Path(key_dir)))
    try:
        chain.open()
    except (AuditUnavailable, OSError):
        raise ValueError("AUDIT_DIR cannot be locked or opened") from None
    return chain


class Publisher:
    """Writes the signed bundle call-state reads (bundle.reconcile): after every committed operation and every
    INTERVAL seconds, so a failed write is caught up. A failure is logged and never reaches the operation."""
    INTERVAL = 5.0

    def __init__(self, store: Store, root: Path, keys: KeyRing, *, lock_timeout: float = 2.0):
        self.store, self.root, self.keys, self.lock_timeout = store, root, keys, lock_timeout
        self._mutex = threading.Lock()
        self._fault: str | None = None  # the last failure logged: the 5 s retry logs a fault once, then on change

    def run(self) -> None:
        with self._mutex:  # the hook and the loop never publish at once in this process (bundle.py locks across processes)
            try:
                self.keys.reload()  # a key added by `stack.sh rotate-bundle-key` signs from the next publish
                if self._stale():  # rotation or a new image: publish again now, under the new key and hashes
                    self.store.transaction(self._bump)
                bundle.reconcile(self.store, self.root, self.keys, now=datetime.now(timezone.utc), lock_timeout=self.lock_timeout,
                                 check=(_flow, bundle.locks_check))
                self._fault = None
            except Exception as e:  # the next run retries; the type name (and a bundle code) only, never a path or key material
                if (fault := f"{type(e).__name__} {getattr(e, 'code', '')}") != self._fault:
                    self._fault = fault
                    log.warning("studio bundle publish failed: %s", fault)

    def _stale(self) -> bool:
        """The CURRENT bundle's manifest (not verified here: the reader verifies) is signed by an older key or carries
        another image's catalogue, floor or packs hash, which call-state refuses as stale_image. False when there is none."""
        try:
            name = (self.root / "CURRENT").read_text().split()[0]
            m = json.loads((self.root / name / "manifest.json").read_bytes())
            got = (m.get("kid"), m.get("catalogue_sha256"), m.get("floor_sha256"), m.get("packs_sha256"))
        except (OSError, ValueError, IndexError, AttributeError):
            return False
        return got != (self.keys.current_kid, bundle.CATALOGUE_SHA, bundle.FLOOR_SHA256, bundle.PACKS_SHA256)

    def _bump(self) -> None:
        """One new seq per stale bundle: while that publish is still pending (or failing), no further bump."""
        if int(self.store.meta_get("desired_seq") or 0) == int(self.store.meta_get("published_seq") or 0):
            self.store.meta_incr("desired_seq")

    def loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.run()
            stop.wait(self.INTERVAL)


def make_publisher(store: Store, env=os.environ) -> Publisher | None:
    """STUDIO_PUBLISHED (the bundle volume) and STUDIO_BUNDLE_KEY_DIR (its own MAC key ring, never the audit key) together,
    or neither: then nothing reaches call-state and the start says so."""
    root, key_dir = env.get("STUDIO_PUBLISHED"), env.get("STUDIO_BUNDLE_KEY_DIR")
    if not (root and key_dir):
        if root or key_dir:
            raise ValueError("STUDIO_PUBLISHED and STUDIO_BUNDLE_KEY_DIR go together")
        log.warning("studio: no STUDIO_PUBLISHED: live versions do not reach call-state")
        return None
    if Path(key_dir).resolve() == Path(env.get("AUDIT_KEY_DIR") or "/nonexistent").resolve():
        raise ValueError("the bundle key ring must not be the audit key ring")
    return Publisher(store, Path(root), KeyRing(Path(key_dir)))


def studio_db(env=os.environ) -> Path:
    return Path(env.get("STUDIO_DB", "/data/studio.db"))


def make_studio(store: Store, chain, env, publisher: Publisher | None) -> Studio:
    # the active studio agents and tools, so a flow can name a studio agent; built-ins only on a stored fault
    return Studio(store, StudioAudit(chain), make_validators(store), lambda: bundle.store_activeset(store),
                  on_change=publisher.run if publisher else None, **switches(env))


def build_service(env=os.environ, *, chain=None, staff: StaffContext | None = None,
                  roles: Callable[[str], str | None] | None = None, port: int = 8804) -> FastAPI:
    chain = chain or _chain(env)
    gateway = GatewayStaff()
    staff, roles = staff or gateway, roles or gateway.role
    store = Store(studio_db(env))
    assistant = AssistantStore(store)
    publisher = make_publisher(store, env)
    studio = make_studio(store, chain, env, publisher)
    staging = Staging(studio, assistant, chain, roles=roles, checks=make_draft_checks(store))
    svc = AssistantServices(assistant, staging, LocalPort(studio, assistant, chain, staging, roles=roles),
                            JobStore(store, chain), roles)
    app = routes.build_app(studio, staff, decider=routes.studio_decider(chain), ports={port: "internal"},
                           assistant=svc)
    app.state.publisher = publisher
    app.state.studio = studio
    return app


def with_token(app: FastAPI, env=os.environ) -> TokenPeer:
    """For plain http: the app behind the bearer token. Without a token file there is nothing to authenticate with, so no start."""
    path = env.get("STUDIO_SERVICE_TOKEN_FILE")
    if not path:
        raise ValueError("STUDIO_SERVICE_TOKEN_FILE is required on plain http")
    gateway = env.get("STUDIO_GATEWAY_TOKEN_FILE")  # optional: without it the staff routes stay unreachable on plain http
    return TokenPeer(app, read_secret_file(path, entry="studio-service-token").reveal(),
                     read_secret_file(gateway, entry="studio-gateway-token").reveal() if gateway else None)

