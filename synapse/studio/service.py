"""The studio HTTP service: the route table of routes.py on a real store, audit chain and job queue.

Two things are not built yet and stay closed: the staff seam (piece 19: the gateway and the staff directory). With no staff
provider every staff route answers 401, and with no role directory every assistant tool call is refused. The machine routes
(health, jobs, the worker's port) work now; they are authenticated by the mTLS peer identity, or on plain http (`with_token`) by a bearer
token whose file STUDIO_SERVICE_TOKEN_FILE names (its identity is studio-assistant)."""
import hmac
import os
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI
from pydantic import ValidationError

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing
from synapse.providers.secrets import read_secret_file
from synapse.studio import routes
from synapse.studio.activeset import ActiveSet, builtin_activeset
from synapse.studio.api.assistant import AssistantServices
from synapse.studio.api.staff import StaffContext
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.worker import LocalPort
from synapse.studio.audit import StudioAudit
from synapse.studio.blocks.agent import AgentDef, validate_agent
from synapse.studio.blocks.common import BlockIssue
from synapse.studio.blocks.guardrail import GuardrailDef, validate_guardrail
from synapse.studio.blocks.policy import PolicyDef, validate_policy_def
from synapse.studio.blocks.template import TemplateDef, validate_template
from synapse.studio.blocks.tool import ToolDef, validate_tool
from synapse.studio.jobs import JobStore
from synapse.studio.ops import Studio
from synapse.studio.store import Store

WORKER = "studio-assistant"  # the identity a valid bearer token stands for


def _validator(model, check, arg=None):
    def run(body: dict, active: ActiveSet) -> list[BlockIssue]:
        try:
            m = model.model_validate(body)
        except ValidationError as e:
            return [BlockIssue("schema", ".".join(str(p) for p in e.errors()[0]["loc"])[:40], "does not match the block's schema")]
        return list(check(m) if arg is None else check(m, arg(active)))
    return run


# flow and binding have no adapter yet: a draft of those kinds is refused with no_validator (fail closed)
VALIDATORS = {"tool": _validator(ToolDef, validate_tool), "guardrail": _validator(GuardrailDef, validate_guardrail),
              "policy": _validator(PolicyDef, validate_policy_def),
              "agent": _validator(AgentDef, validate_agent, lambda a: a.directory()),
              "template": _validator(TemplateDef, validate_template, lambda a: a.to_flow_catalogue())}


class TokenPeer:
    """Pure ASGI. A request with no mTLS peer and a valid bearer token gets the worker's identity; any other request keeps
    no peer, and the decider answers 401."""

    def __init__(self, app, token: str):
        self.app, self._token = app, token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            state = scope.setdefault("state", {})
            if state.get("peer") is None:
                auth = dict(scope["headers"]).get(b"authorization", b"")
                scheme, _, presented = auth.partition(b" ")
                if scheme == b"Bearer" and presented and hmac.compare_digest(presented, self._token):
                    state["peer"] = WORKER
        await self.app(scope, receive, send)


def tls_policy() -> dict[str, frozenset[str]]:
    """Which peer may call which route, from the route table: staff routes only from the gateway, the queue and the worker's
    routes only from studio-assistant, health from any CA-issued identity."""
    who = {"studio.job_work": {WORKER}, "health.read": {"*"}}
    return {f"{r.method} {r.path}": frozenset(who.get(r.action, {WORKER} if r.handler == "assistant_tool" else {"staff-gateway"}))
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


def build_service(env=os.environ, *, chain=None, staff: StaffContext | None = None,
                  roles: Callable[[str], str | None] = lambda user: None, port: int = 8804) -> FastAPI:
    chain = chain or _chain(env)
    store = Store(Path(env.get("STUDIO_DB", "/data/studio.db")))
    assistant = AssistantStore(store)
    studio = Studio(store, StudioAudit(chain), VALIDATORS, lambda: frozenset(), builtin_activeset,
                    owner_os_user=env.get("STUDIO_OWNER_OS_USER") or None)
    staging = Staging(studio, assistant, chain, roles=roles)
    svc = AssistantServices(assistant, staging, LocalPort(studio, assistant, chain, staging, roles=roles),
                            JobStore(store, chain), roles)
    app = routes.build_app(studio, None, staff or _NoStaff(), decider=routes.studio_decider(chain), ports={port: "internal"},
                           assistant=svc)
    return app


def with_token(app: FastAPI, env=os.environ) -> TokenPeer:
    """For plain http: the app behind the bearer token. Without a token file there is nothing to authenticate with, so no start."""
    path = env.get("STUDIO_SERVICE_TOKEN_FILE")
    if not path:
        raise ValueError("STUDIO_SERVICE_TOKEN_FILE is required on plain http")
    return TokenPeer(app, read_secret_file(path, entry="studio-service-token").reveal())


class _NoStaff:
    def subject(self, request):
        return None  # until piece 19: every staff route is a 401
