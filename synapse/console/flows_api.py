"""Catalogue, flows and lines routes. The flow package does the work; this module is the HTTP skin around it.

Every state change writes its console audit rows (closed reason codes, `flow@version`, no graph or layout content)
and calls the store with actor `u<user id>` and channel `console`. The seams are injected:
`publish_event(kind, payload)` for the live stream, `adopt(flow, version)` so a bind is never answered 200 unless
call-state took it. The default `adopt` refuses (a bind is never 200 without call-state); `publish_event` defaults to doing nothing.
A publish waits for call-state to adopt the set (a call start only compares stamps and adopts a change on a thread).
"""
import json
import logging
import math
import os
import re
import threading
import types
import typing
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import anyio

from synapse.flow import lines, loader, model, simulate, store, validate as flow_validate
from synapse.flow import gate
from synapse.flow.gate import graph_engine_off_text
from synapse.flow.catalogue import Catalogue
from synapse.flow.connectors import ConnectorExportError, exported, publish_catalogue
from synapse.flow.graphview import from_graph_view, graph_view
from synapse.flow.loader import FlowFormatError
from synapse.flow.lock import LockTimeout
from synapse.prompts.registry import PROMPTS_ROOT, load_active
from synapse.tools.spec import builtin_specs
from synapse.versioned import write_atomic
from synapse.workers import lines as spoken
from .auth import Subject, audit, require
from .authz import authorize
from .callstate_client import NotConfigured
from .errors import ApiError
from .names import visible

log = logging.getLogger("synapse.console")
CHANNEL = "console"
LAYOUT_MAX = 256 * 1024
LAYOUT_COORD_MAX = 1_000_000
REASON_MAX = 200
_RULE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")


@dataclass(frozen=True)
class AdoptResult:
    ok: bool
    reason: str = ""


def _adopt_refused(flow: str, version: str) -> AdoptResult:
    """The default: with no call-state to confirm a binding, a bind is refused (create_app swaps in the real adopter)."""
    raise NotConfigured("missing")


@dataclass
class FlowsConfig:
    root: Path = store.FLOWS_ROOT
    prompts_root: Path = PROMPTS_ROOT
    publish_event: Callable[[str, dict], None] = lambda kind, payload: None
    adopt: Callable[[str, str], AdoptResult] = _adopt_refused
    lock: threading.Lock = field(default_factory=threading.Lock)  # the store assumes one writer at a time
    # the studio's flow catalogue, read as the staff member (create_app wires the studio gateway's); None answers 503
    catalogue: Callable[[Request, Subject], Awaitable[Catalogue]] | None = None



class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FieldOut(_Out):
    name: str
    kind: Literal["string", "int", "bool", "enum", "list", "map"]
    required: bool
    min: int | None = None
    max: int | None = None
    options: list[str] | None = None


class EventsOut(_Out):
    fixed: list[str]
    prefixes: list[str]


class StepTypeOut(_Out):
    type: str
    fields: list[FieldOut]
    events: EventsOut


class AgentOut(_Out):
    id: str
    label: str
    tools: list[str]
    prompt_version: str | None


class ToolOut(_Out):
    name: str
    label: str
    state_changing: bool
    kind: Literal["lookup", "bank_action", "session", "memory", "knowledge", "connector", "control"]
    side_effect: Literal["read", "write"]
    state: str


class LineKindOut(_Out):
    id: str
    kind: Literal["fixed", "built"]
    label: str
    text: str | None = None


class CatalogueOut(_Out):
    step_types: list[StepTypeOut]
    agents: list[AgentOut]
    tools: list[ToolOut]
    lines: list[LineKindOut]
    limits: dict[str, int]


class VersionOut(_Out):
    version: str
    state: str
    sha256: str
    created_at: str
    by: str


class BindingOut(_Out):
    line: str
    version: str
    test_only: bool


class FlowOut(_Out):
    name: str
    description: str
    active: str | None
    versions: list[VersionOut]
    bindings: list[BindingOut] | None = None
    can: list[str]


class FlowList(_Out):
    items: list[FlowOut]
    next: str | None = None


class VersionDetail(_Out):
    name: str
    version: str
    state: str
    sha256: str
    graph: dict
    layout: dict | None
    can: list[str]


class IssueOut(_Out):
    code: str
    severity: Literal["error", "warning"]
    step: str | None = None
    event: str | None = None
    message: str
    path: str | None = None


class CoverageOut(_Out):
    edges: int
    covered: int


class ValidateOut(_Out):
    ok: bool
    issues: list[IssueOut]
    coverage: CoverageOut
    picture: str | None = None


class DraftOut(_Out):
    version: str
    state: Literal["candidate"]
    sha256: str
    picture: str | None = None


class CheckOut(_Out):
    name: str
    ok: bool
    detail: str


class GateOut(_Out):
    ok: bool
    checks: list[CheckOut]


class PublishOut(_Out):
    state: Literal["active"]
    gate: GateOut


class RejectOut(_Out):
    state: Literal["rejected"]


class LineOut(_Out):
    id: str
    label: str
    number: str | None
    flow: str
    version: str
    test_only: bool
    bound_at: str | None
    by: str | None
    can: list[str]


class LineList(_Out):
    items: list[LineOut]
    next: str | None = None


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BaseRef(_In):
    version: str = Field(max_length=16)
    sha256: str = Field(max_length=64)


class ValidateIn(_In):
    graph: dict[str, Any]


class DraftIn(_In):
    graph: dict[str, Any]
    layout: dict[str, Any] | None = None
    base: BaseRef | None


class PublishIn(_In):
    sha256: str = Field(max_length=64)


class RejectIn(_In):
    reason: str = Field(max_length=REASON_MAX)


class Pinned(_In):
    flow: str = Field(max_length=40)
    version: str = Field(max_length=16)


E164 = r"^\+[1-9][0-9]{6,14}$"


class LineIn(Pinned):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")
    label: str = Field(min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]+$")
    number: str | None = Field(None, max_length=16, pattern=E164)
    test_only: bool = False


class BindIn(Pinned):
    expected: Pinned
    number: str | None = Field(None, max_length=16, pattern=E164)



def _peel(ann) -> tuple[Any, list]:
    """The plain type under `X | None` and Annotated[...], and the constraints found on the way."""
    meta: list = []
    while True:
        if typing.get_origin(ann) is typing.Annotated:
            ann, *more = typing.get_args(ann)
            meta += more
        elif typing.get_origin(ann) in (typing.Union, types.UnionType):
            ann = next(a for a in typing.get_args(ann) if a is not type(None))
        else:
            return ann, meta


def _field(name: str, info) -> dict:
    ann, meta = _peel(info.annotation)
    origin = typing.get_origin(ann)
    if origin is typing.Literal:
        return {"name": name, "kind": "enum", "required": info.is_required(), "options": [str(a) for a in typing.get_args(ann)]}
    kind = ("bool" if ann is bool else "int" if ann is int else "string" if ann is str else
            "list" if origin is list else "map" if origin is dict else None)
    if kind is None:
        raise TypeError(f"catalogue: no kind for field {name}")
    out: dict[str, int] = {}
    for m in [*meta, *info.metadata]:
        for src, dst in (("ge", "min"), ("le", "max"), ("min_length", "min"), ("max_length", "max")):
            if getattr(m, src, None) is not None:
                out[dst] = getattr(m, src)
    return {"name": name, "kind": kind, "required": info.is_required(), **out}


def step_types() -> list[dict]:
    """Derived from the loader's models and the validator's event tables: one source of truth."""
    out = []
    for cls in typing.get_args(typing.get_args(model.Step)[0]):
        kind = typing.get_args(cls.model_fields["type"].annotation)[0]
        out.append({"type": kind,
                    "fields": [_field(n, i) for n, i in cls.model_fields.items() if n not in ("type", "on", "set", "when")],
                    "events": {"fixed": sorted(flow_validate.EVENTS_BY_TYPE[kind]),
                               "prefixes": list(flow_validate.PREFIXES_BY_TYPE.get(kind, ()))}})
    return out


LABELS = {"front_door": "Welcome"}  # display names only; matches agentLabel in the console (P7: titles from the definitions)


def _label(ident: str) -> str:
    return LABELS.get(ident) or ident.replace("_", " ").capitalize()


def _prompt_version(agent: str, prompts_root: Path) -> str | None:
    try:
        return load_active(agent, prompts_root).version
    except Exception as e:
        log.warning("prompt registry: no active prompt for %s: %s", agent, type(e).__name__)
        return None


def catalogue(prompts_root: Path, cat: Catalogue) -> dict:
    agents = sorted(cat.agents)
    texts = {i: getattr(spoken, i, None) for i in sorted(cat.line_ids)}
    return {
        "step_types": step_types(),
        "agents": [{"id": a, "label": _label(a), "tools": sorted(t.name for t in cat.tools if a in t.agents),
                    "prompt_version": _prompt_version(a, prompts_root)} for a in agents],
        "tools": sorted(_builtin_entries(cat) + _connector_entries(cat), key=lambda t: t["name"]),
        "lines": [{"id": i, "kind": "fixed" if isinstance(t, str) else "built", "label": _label(i),
                   **({"text": t} if isinstance(t, str) else {})} for i, t in texts.items()],
        "limits": {"max_steps": model.MAX_STEPS, "max_events": model.MAX_EVENTS, "max_tools": model.MAX_TOOLS,
                   "max_bytes": model.MAX_BYTES, "max_depth": model.MAX_DEPTH, "layout_max_bytes": LAYOUT_MAX,
                   "reason_max": REASON_MAX},
    }


def _builtin_entries(cat: Catalogue) -> list[dict]:
    specs = builtin_specs()
    out = []
    for t in cat.tools:
        s = specs.get(t.name)
        kind = s.kind if s else "bank_action" if t.state_changing else "lookup"
        side = s.side_effect if s else "write" if t.state_changing or t.writes else "read"
        out.append({"name": t.name, "label": _label(t.name), "state_changing": t.state_changing, "kind": kind,
                    "side_effect": side, "state": "active"})
    return out


def _connector_entries(cat: Catalogue) -> list[dict]:
    """The connector tools in TOOLS_EXPORT that a step could list. No or an unreadable export: none."""
    path = os.environ.get("TOOLS_EXPORT")
    try:
        tools = exported(path) if path else {}
    except ConnectorExportError:
        log.warning(json.dumps({"event": "tools_export_unreadable"}))
        return []
    return [{"name": n, "label": _label(n), "state_changing": False, "kind": "connector", "side_effect": "read", "state": s}
            for n, s in tools.items()
            if model.NAME_ID.fullmatch(n) and n not in flow_validate.NOT_CONNECTORS and cat.tool(n) is None]



def _actor(who: Subject) -> str:
    return who.user.staff_id


def _namer(request: Request, who: Subject) -> Callable[[str | None, str | None], str | None]:
    """Shows a console actor (channel console: a staff id) as that staff user's name when the viewer may see that user
    (names.visible), else the actor as stored."""
    ctx, seen = request.app.state.ctx, {}

    def name(actor: str | None, channel: str | None) -> str | None:
        if channel != CHANNEL or actor is None:
            return actor
        if actor not in seen:
            seen[actor] = visible(ctx, who.user, [actor]).get(actor, actor)
        return seen[actor]
    return name


def _can(who: Subject, *actions: str) -> list[str]:
    return [a for a in actions if authorize(who.user, a).allowed]


@contextmanager
def _store_errors():
    try:
        yield
    except store.FlowRegistryError as e:
        log.error(json.dumps({"event": "flow_store_unreadable", "error_type": type(e).__name__}))
        raise ApiError(503, "dependency_down", "The flow store cannot be read right now.") from None
    except LockTimeout:
        raise ApiError(409, "flows_busy", "The flows are being changed by someone else. Try again in a moment.") from None


@contextmanager
def _close_attempt(ctx, who: Subject, action: str, resource: str, own: tuple = (store.PublishRefused,)):
    """After an "attempt" audit row, any failure closes it with exactly one terminal row and a fixed reason (never
    the exception text). `own` are exceptions the caller turns into its own terminal row, so they pass untouched."""
    try:
        yield
    except own:
        raise
    except Exception as e:
        busy = isinstance(e, ApiError) and e.code == "flows_busy"
        audit(ctx, who.user.staff_id, action, resource, "refused" if busy else "error", "flows_busy" if busy else "upstream_down")
        if isinstance(e, OSError):
            log.error(json.dumps({"event": "flow_store_failed", "error_type": type(e).__name__}))
            raise ApiError(503, "dependency_down", "The flow store cannot be read right now.") from None
        raise


def _names(flow: str, version: str | None = None) -> None:
    try:
        store.check_names(flow, version)
    except ValueError:
        raise ApiError(404, "not_found", "Nothing was found here.") from None


def _registry(cfg: FlowsConfig) -> store.FlowRegistry:
    with _store_errors():
        return store._read_registry(cfg.root, missing_ok=True)


def _version_or_404(cfg: FlowsConfig, flow: str, version: str) -> store.VersionEntry:
    _names(flow, version)
    entry = _registry(cfg).flows.get(flow)
    v = entry.versions.get(version) if entry else None
    if v is None:
        raise ApiError(404, "not_found", "Nothing was found here.")
    return v


def _rule(e: Exception) -> str:
    head = str(e).split(":", 1)[0]
    return head if _RULE.fullmatch(head) else "invalid_flow"


def _issue(i: flow_validate.Issue) -> dict:
    return {"code": i.code, "severity": "error", **({"step": i.step} if i.step else {}), "message": i.message,
            **({"path": i.path} if i.path else {})}


def _studio(cfg: FlowsConfig, request: Request, who: Subject) -> Catalogue:
    """The studio's flow catalogue: a flows/ document is checked against the agents a call would pin. Every role that edits
    flows holds studio.read. Called from a sync route, so from a worker thread."""
    if cfg.catalogue is None:
        raise ApiError(503, "not_configured", "The studio is not configured on this server.")
    return anyio.from_thread.run(cfg.catalogue, request, who)


def _check_doc(cfg: FlowsConfig, graph: dict, cat: Catalogue) -> tuple[model.FlowDoc | None, list[dict], dict]:
    with _store_errors():
        return publish_check(graph, cat, flows=store.active_docs(cfg.root))


def _picture(doc: model.FlowDoc | None) -> str:
    """The Mermaid picture of the document's LangGraph graph; empty when there is no document or it cannot be built."""
    from synapse.workers.flow_graph import compile_check
    return compile_check(doc).picture if doc is not None else ""


def publish_check(graph: dict, cat: Catalogue,
                  flows: Callable[[str], model.FlowDoc | None] | None = None) -> tuple[model.FlowDoc | None, list[dict], dict]:
    """check_graph in publish mode: a connector tool must be registered in TOOLS_EXPORT, and an unreadable export is one issue."""
    try:
        cat = publish_catalogue(cat)
    except ConnectorExportError:
        return None, [{"code": "tools_export_unreadable", "severity": "error",
                       "message": "The tools export cannot be read, so connector tools cannot be checked."}], {"edges": 0, "covered": 0}
    return check_graph(graph, cat, flows=flows)


def check_graph(graph: dict, cat: Catalogue,
                flows: Callable[[str], model.FlowDoc | None] | None = None) -> tuple[model.FlowDoc | None, list[dict], dict]:
    """The document the graph builds (None when the loader refuses it), every issue found against `cat`, and the edge
    coverage. `flows` resolves call targets; the graph compile check runs too, so a graph it cannot build is an issue."""
    try:
        doc = from_graph_view(graph)
    except (FlowFormatError, RecursionError) as e:
        code = _rule(e) if isinstance(e, FlowFormatError) else "depth_exceeded"
        return None, [{"code": code, "severity": "error",
                       "message": str(e)[:300] if isinstance(e, FlowFormatError) else "The graph is nested too deeply."}], \
            {"edges": 0, "covered": 0}
    issues = [_issue(i) for i in gate.check(doc, cat, flows=flows)]
    walk = simulate.walk(doc, cat)
    issues += [_issue(i) for i in walk.issues]
    if walk.edges_covered != walk.edges:
        issues.append({"code": "edge_not_covered", "severity": "error",
                       "message": f"{walk.edges - walk.edges_covered} of {walk.edges} edges have no witness path"})
    return doc, issues, {"edges": walk.edges, "covered": walk.edges_covered}


def _layout_path(cfg: FlowsConfig, flow: str, version: str) -> Path:
    return cfg.root / flow / f"{version}.layout.json"


def check_layout(layout: Any, node_ids: set[str]) -> dict:
    """{node id: {x, y}} with finite numbers, for nodes of the graph, within the size cap. ValueError otherwise."""
    if not isinstance(layout, dict):
        raise ValueError("layout must be an object")
    out = {}
    for k, v in layout.items():
        if k not in node_ids:
            raise ValueError("layout names a node the graph does not have")
        if not isinstance(v, dict) or set(v) != {"x", "y"}:
            raise ValueError("a position holds exactly x and y")
        for c in v.values():
            if isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) or abs(c) > LAYOUT_COORD_MAX:
                raise ValueError("a coordinate is a finite number")
        out[k] = {"x": v["x"], "y": v["y"]}
    if len(json.dumps(out)) > LAYOUT_MAX:
        raise ValueError("layout is too large")
    return out


def _read_layout(cfg: FlowsConfig, flow: str, version: str, node_ids: set[str]) -> dict | None:
    try:
        raw = _layout_path(cfg, flow, version).read_bytes()
        if len(raw) > LAYOUT_MAX:
            return None
        return check_layout(json.loads(raw), node_ids)
    except (OSError, ValueError, RecursionError):
        return None


def _latest(entry: store.FlowEntry | None) -> str | None:
    return max(entry.versions, key=lambda k: int(k[1:])) if entry and entry.versions else None


def _refuse(ctx_who: Subject, request: Request, action: str, resource: str, reason: str, status: int, code: str,
            message: str, details: dict | None = None) -> ApiError:
    audit(request.app.state.ctx, ctx_who.user.staff_id, action, resource, "refused", reason)
    return ApiError(status, code, message, details)


def _stamp_row(rows: list[dict], flow: str, line: str) -> tuple[str | None, str | None, str | None]:
    """When, by whom and on which channel a line was last bound, read from the flow audit trail."""
    for r in reversed(rows):
        if r["flow"] == flow and r["action"] in ("bind", "rebind") and (
                r["reason"].startswith(f"bind {line} to ") or r["reason"].startswith(f"{line}: ")):
            return r["at"], r["actor"], r["channel"]
    return None, None, None


def build_router(cfg: FlowsConfig) -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.get("/catalogue", response_model=CatalogueOut, response_model_exclude_unset=True)
    def get_catalogue(request: Request, who: Subject = Depends(require("flows.read"))):
        return catalogue(cfg.prompts_root, _studio(cfg, request, who))

    @r.get("/flows", response_model=FlowList, response_model_exclude_unset=True)
    def list_flows(request: Request, who: Subject = Depends(require("flows.read"))):
        reg, items, name_of = _registry(cfg), [], _namer(request, who)
        try:
            pinned = lines.list_lines(cfg.root)
        except (store.FlowRegistryError, LockTimeout, OSError) as e:
            log.error(json.dumps({"event": "flow_lines_unreadable", "error_type": type(e).__name__}))
            pinned = None
        for name, entry in sorted(reg.flows.items()):
            shown = store._active(entry) or _latest(entry)
            with _store_errors():
                description = store.read(name, shown, cfg.root).description if shown else ""
            created = {t.version: t.at for t in entry.transitions if t.from_state is None}
            items.append({"name": name, "description": description, "active": store._active(entry),
                          "versions": [{"version": k, "state": v.state, "sha256": v.sha256,
                                        "created_at": created.get(k, v.state_changed_at), "by": name_of(v.by, v.channel)}
                                       for k, v in sorted(entry.versions.items())],
                          **({} if pinned is None else {"bindings": [
                              {"line": p["id"], "version": p["version"], "test_only": p["exposure"] == "test_only"}
                              for p in pinned if p["flow"] == name]}),
                          "can": _can(who, "flows.draft", "flows.publish")})
        return {"items": items, "next": None}

    @r.get("/flows/{name}/versions/{version}", response_model=VersionDetail)
    def get_version(name: str, version: str, who: Subject = Depends(require("flows.read"))):
        v = _version_or_404(cfg, name, version)
        with _store_errors():
            doc = store.read(name, version, cfg.root)
        view = graph_view(doc)
        return {"name": name, "version": version, "state": v.state, "sha256": v.sha256, "graph": view,
                "layout": _read_layout(cfg, name, version, {n["id"] for n in view["nodes"]}),
                "can": _can(who, "flows.draft") + (_can(who, "flows.publish") if v.state == "candidate" else [])}

    @r.post("/flows/validate", response_model=ValidateOut, response_model_exclude_unset=True)
    def validate_graph(body: ValidateIn, request: Request, who: Subject = Depends(require("flows.draft"))):
        doc, issues, coverage = _check_doc(cfg, body.graph, _studio(cfg, request, who))
        return {"ok": not issues, "issues": issues, "coverage": coverage, "picture": _picture(doc)}

    @r.post("/flows/{name}/drafts", status_code=201, response_model=DraftOut)
    def draft(name: str, body: DraftIn, request: Request, who: Subject = Depends(require("flows.draft"))):
        try:
            store.check_names(name)
        except ValueError:
            raise ApiError(400, "invalid_name", "The flow name is not valid.") from None
        ctx, action = request.app.state.ctx, "flows.draft"
        cat = _studio(cfg, request, who)  # before the lock: a network read
        with cfg.lock:
            entry = _registry(cfg).flows.get(name)
            latest = _latest(entry)
            if (body.base is None) != (latest is None) or (
                    latest and (body.base.version, body.base.sha256) != (latest, entry.versions[latest].sha256)):
                raise _refuse(who, request, action, f"{name}@new", "stale_base", 409, "stale_base",
                              "The flow has changed since you opened it.")
            doc, issues, _ = _check_doc(cfg, body.graph, cat)
            if doc is not None and doc.flow != name:
                issues.append({"code": "flow_name_mismatch", "severity": "error",
                               "message": "The graph is for a different flow than the address."})
            layout = None
            if doc is not None and body.layout is not None:
                try:
                    layout = check_layout(body.layout, set(doc.steps))
                except ValueError:
                    issues.append({"code": "invalid_layout", "severity": "error",
                                   "message": "The layout is not a set of finite positions for the graph's nodes."})
            if issues:
                raise _refuse(who, request, action, f"{name}@new", "invalid_flow", 400, "invalid_flow",
                              "The flow is not valid.", {"issues": issues})
            audit(ctx, who.user.staff_id, action, f"{name}@new", "attempt", "ok")
            try:
                with _close_attempt(ctx, who, action, f"{name}@new"), _store_errors():
                    text = json.dumps(doc.model_dump(mode="json"), indent=2)
                    digest = loader.sha256(doc)
                    change = store.add_candidate(name, text, fmt="json", actor=_actor(who), channel=CHANNEL,
                                                 cat=cat, root=cfg.root)
            except store.PublishRefused as e:
                raise _refuse(who, request, action, f"{name}@new", "invalid_flow", 400, "invalid_flow",
                              "The flow is not valid.", {"issues": [_issue(i) for i in e.issues] or
                                                         [{"code": c, "severity": "error",
                                                           "message": "The flow was refused."} for c in e.reasons]}) from None
            if layout is not None:
                try:
                    _layout_path(cfg, name, change.version).parent.mkdir(parents=True, exist_ok=True)
                    write_atomic(_layout_path(cfg, name, change.version), json.dumps(layout, sort_keys=True).encode())
                except OSError as e:
                    log.error(json.dumps({"event": "layout_not_written", "error_type": type(e).__name__}))
            audit(ctx, who.user.staff_id, action, f"{name}@{change.version}", "success", "ok")
            return {"version": change.version, "state": "candidate", "sha256": digest, "picture": _picture(doc)}

    @r.post("/flows/{name}/versions/{version}/publish", response_model=PublishOut, response_model_exclude_none=True)
    def publish(name: str, version: str, body: PublishIn, request: Request,
                who: Subject = Depends(require("flows.publish"))):
        ctx, action, res = request.app.state.ctx, "flows.publish", f"{name}@{version}"
        cat = _studio(cfg, request, who)  # before the lock: a network read
        with cfg.lock:
            v = _version_or_404(cfg, name, version)
            if body.sha256 != v.sha256:
                raise _refuse(who, request, action, res, "sha_mismatch", 409, "sha_mismatch",
                              "The version is not the one you reviewed.")
            audit(ctx, who.user.staff_id, action, res, "attempt", "ok")
            try:
                with _close_attempt(ctx, who, action, res), _store_errors():
                    store.publish(name, version, actor=_actor(who), channel=CHANNEL, approval=None,
                                  reason="published from the console", cat=cat, root=cfg.root)
            except store.PublishRefused as e:
                message = ("The gate refused this version: " + graph_engine_off_text() + "."
                           if "graph_engine_off" in e.reasons else "The gate refused this version.")
                raise _refuse(who, request, action, res, "publish_refused", 409, "publish_refused",
                              message, {"reasons": list(e.reasons)}) from None
            audit(ctx, who.user.staff_id, action, res, "success", "ok")
            try:
                with _store_errors():
                    gate = _registry(cfg).flows[name].versions[version].gate or {}
                agents, walk = gate.get("agents", []), gate.get("walk", {})
                checks = [{"name": "validation", "ok": True, "detail": "no issues"},
                          {"name": "agents_active", "ok": True, "detail": ", ".join(agents) or "no agent steps"},
                          {"name": "walk", "ok": True, "detail": f"{walk.get('edges_covered')} of {walk.get('edges')} edges covered"}]
            except Exception as e:
                log.error(json.dumps({"event": "publish_gate_read_failed", "error_type": type(e).__name__}))
                checks = []
            out = {"state": "active", "gate": {"ok": True, "checks": checks}}
        try:  # a call only compares stamps and adopts on a thread, so the publisher waits until call-state holds the set
            cfg.adopt(name, version)  # the publish is committed: an unadopted set is picked up by the next call's stamp check
        except NotConfigured:
            pass
        except Exception as e:
            log.warning(json.dumps({"event": "publish_adopt_failed", "error_type": type(e).__name__}))
        _emit(cfg, "flow.published", {"flow": name, "version": version, "sha256": v.sha256})
        return out

    @r.post("/flows/{name}/versions/{version}/reject", response_model=RejectOut)
    def reject(name: str, version: str, body: RejectIn, request: Request,
               who: Subject = Depends(require("flows.publish"))):
        ctx, action, res = request.app.state.ctx, "flows.reject", f"{name}@{version}"
        try:
            reason = store.one_line(body.reason)
        except ValueError:
            raise ApiError(400, "invalid_reason", "A reason is one line of 1 to 200 characters.") from None
        with cfg.lock:
            _version_or_404(cfg, name, version)
            audit(ctx, who.user.staff_id, action, res, "attempt", "ok")
            try:
                with _close_attempt(ctx, who, action, res), _store_errors():
                    store.reject(name, version, reason, actor=_actor(who), channel=CHANNEL, root=cfg.root)
            except store.PublishRefused as e:
                raise _refuse(who, request, action, res, "publish_refused", 409, "publish_refused",
                              "Only a candidate can be rejected.", {"reasons": list(e.reasons)}) from None
            audit(ctx, who.user.staff_id, action, res, "success", "ok")
        return {"state": "rejected"}


    def line_item(row: dict, rows: list[dict], who: Subject, name_of) -> dict:
        at, by, channel = _stamp_row(rows, row["flow"], row["id"])
        return {"id": row["id"], "label": row["label"], "number": row["number"], "flow": row["flow"],
                "version": row["version"], "test_only": row["exposure"] == "test_only", "bound_at": at, "by": name_of(by, channel),
                "can": _can(who, "lines.bind")}

    def adopt_or_undo(who: Subject, request: Request, action: str, res: str, flow: str, version: str, undo) -> None:
        """Call-state takes the binding or `undo` puts the line back; never a bind without call-state's yes."""
        ctx = request.app.state.ctx
        try:
            result = cfg.adopt(flow, version)
        except Exception as e:
            log.error(json.dumps({"event": "adopt_failed", "error_type": type(e).__name__}))
            undo()
            audit(ctx, who.user.staff_id, action, res, "refused", "bind_refused")
            if isinstance(e, NotConfigured):
                raise ApiError(503, "not_configured", "Live call-state is not configured here, so the binding was put back.") from None
            raise ApiError(503, "dependency_down", "Call-state could not take the binding, so it was put back.") from None
        if not result.ok:
            undo()
            reason = result.reason if _CODE.fullmatch(result.reason or "") else "adopt_refused"
            raise _refuse(who, request, action, res, "bind_refused", 409, "bind_refused",
                          "Call-state did not take the binding, so it was put back.", {"reasons": [reason]})

    @r.get("/lines", response_model=LineList)
    def get_lines(request: Request, who: Subject = Depends(require("lines.read"))):
        with _store_errors():
            rows, entries = store.audit_rows(cfg.root), lines.list_lines(cfg.root)
        name_of = _namer(request, who)
        return {"items": [line_item(e, rows, who, name_of) for e in entries], "next": None}

    @r.post("/lines", response_model=LineOut)
    def create_line(body: LineIn, request: Request, response: Response, who: Subject = Depends(require("lines.bind"))):
        """Create a line. The same line, flow and version again is 200 and changes nothing; 201 when it was made."""
        ctx, action = request.app.state.ctx, "lines.bind"
        if not model.FLOW_ID.fullmatch(body.flow) or not re.fullmatch(r"v[0-9]{3}", body.version):
            raise ApiError(400, "invalid_request", "The request is not valid.")
        res = f"{body.flow}@{body.version}"
        with cfg.lock:
            with _store_errors():
                have = lines.list_lines(cfg.root)
            current = next((e for e in have if e["id"] == body.id), None)
            if current is not None:
                if (current["flow"], current["version"]) != (body.flow, body.version):
                    raise _refuse(who, request, action, res, "bind_refused", 409, "line_exists",
                                  f"That line is bound to {current['flow']}@{current['version']}; rebind it with POST /api/lines/{body.id}/bind.")
                with _store_errors():
                    return line_item(current, store.audit_rows(cfg.root), who, _namer(request, who))
            if body.number is not None and any(e["number"] and lines.norm(e["number"]) == lines.norm(body.number) for e in have):
                raise _refuse(who, request, action, res, "number_taken", 409, "number_taken", "That number is already on another line.")
            reasons = _bind_reasons(cfg, body.flow, body.version)
            if reasons:
                raise _refuse(who, request, action, res, "bind_refused", 409, "bind_refused",
                              "That version cannot be bound.", {"reasons": reasons})
            audit(ctx, who.user.staff_id, action, res, "attempt", "ok")

            def undo() -> None:
                try:
                    lines.unbind(body.id, actor=_actor(who), channel=CHANNEL, root=cfg.root)
                except Exception as e:
                    log.error(json.dumps({"event": "bind_rollback_failed", "error_type": type(e).__name__}))
                    audit(ctx, who.user.staff_id, action, res, "error", "upstream_down")
                    raise ApiError(503, "dependency_down", "The binding could not be put back.") from None

            try:
                with _close_attempt(ctx, who, action, res, (ValueError,)), _store_errors():
                    lines.bind(body.id, body.flow, body.version, number=body.number, label=body.label,
                               exposure="test_only" if body.test_only else "public", actor=_actor(who), channel=CHANNEL,
                               approval=None, root=cfg.root)
            except ValueError:
                raise _refuse(who, request, action, res, "bind_refused", 409, "bind_refused",
                              "That version cannot be bound.", {"reasons": ["not_bindable"]}) from None
            adopt_or_undo(who, request, action, res, body.flow, body.version, undo)
            audit(ctx, who.user.staff_id, action, res, "success", "ok")
            with _store_errors():
                item = next(e for e in lines.list_lines(cfg.root) if e["id"] == body.id)
                out = line_item(item, store.audit_rows(cfg.root), who, _namer(request, who))
        _emit(cfg, "line.bound", {"line": body.id, "flow": body.flow, "version": body.version})
        response.status_code = 201
        return out

    @r.post("/lines/{line_id}/bind", response_model=LineOut)
    def bind(line_id: str, body: BindIn, request: Request, who: Subject = Depends(require("lines.bind"))):
        ctx, action = request.app.state.ctx, "lines.bind"
        for n in (body.flow, body.expected.flow):
            if not model.FLOW_ID.fullmatch(n):
                raise ApiError(400, "invalid_request", "The request is not valid.")
        for n in (body.version, body.expected.version):
            if not re.fullmatch(r"v[0-9]{3}", n):
                raise ApiError(400, "invalid_request", "The request is not valid.")
        res = f"{body.flow}@{body.version}"
        with cfg.lock:
            with _store_errors():
                current = next((e for e in lines.list_lines(cfg.root) if e["id"] == line_id), None)
            if current is None:
                raise ApiError(404, "not_found", "Nothing was found here.")
            if (current["flow"], current["version"]) != (body.expected.flow, body.expected.version):
                raise _refuse(who, request, action, res, "stale_binding", 409, "stale_binding",
                              "The line was bound to something else since you opened it.")
            number = body.number if "number" in body.model_fields_set else current["number"]
            if number is not None and any(e["number"] and lines.norm(e["number"]) == lines.norm(number) for e in lines.list_lines(cfg.root) if e["id"] != line_id):
                raise _refuse(who, request, action, res, "number_taken", 409, "number_taken",
                              "That number is already on another line.")
            reasons = _bind_reasons(cfg, body.flow, body.version)
            if reasons:
                raise _refuse(who, request, action, res, "bind_refused", 409, "bind_refused",
                              "That version cannot be bound.", {"reasons": reasons})
            audit(ctx, who.user.staff_id, action, res, "attempt", "ok")

            def bind_to(flow: str, version: str, number: str | None = current["number"]) -> None:
                lines.bind(line_id, flow, version, number=number, label=current["label"],
                           exposure=current["exposure"], actor=_actor(who), channel=CHANNEL, approval=None, root=cfg.root)

            def undo() -> None:
                try:
                    bind_to(current["flow"], current["version"])
                except Exception as e:
                    log.error(json.dumps({"event": "bind_rollback_failed", "error_type": type(e).__name__}))
                    audit(ctx, who.user.staff_id, action, res, "error", "upstream_down")
                    raise ApiError(503, "dependency_down", "The binding could not be put back.") from None

            try:
                with _close_attempt(ctx, who, action, res, (ValueError,)), _store_errors():
                    bind_to(body.flow, body.version, number)
            except ValueError:
                raise _refuse(who, request, action, res, "bind_refused", 409, "bind_refused",
                              "That version cannot be bound.", {"reasons": ["not_bindable"]}) from None
            adopt_or_undo(who, request, action, res, body.flow, body.version, undo)
            audit(ctx, who.user.staff_id, action, res, "success", "ok")
            out = None
            try:
                with _store_errors():
                    item = next((e for e in lines.list_lines(cfg.root) if e["id"] == line_id), None)
                    out = line_item(item, store.audit_rows(cfg.root), who, _namer(request, who)) if item else None
            except Exception as e:  # the bind is committed: never report failure for it
                log.error(json.dumps({"event": "bind_response_read_failed", "error_type": type(e).__name__}))
            if out is None:
                out = line_item({**current, "flow": body.flow, "version": body.version}, [], who, _namer(request, who))
                out["by"] = _namer(request, who)(_actor(who), CHANNEL)
        _emit(cfg, "line.bound", {"line": line_id, "flow": body.flow, "version": body.version})
        return out

    return r


def _bind_reasons(cfg: FlowsConfig, flow: str, version: str) -> list[str]:
    """Why a line cannot be bound to flow@version, by stable name (empty when it can)."""
    entry = _registry(cfg).flows.get(flow)
    v = entry.versions.get(version) if entry else None
    if v is None:
        return ["unknown_version"]
    if v.state not in lines.BINDABLE:
        return [f"version_{v.state}"]
    try:
        store.read(flow, version, cfg.root)
    except store.FlowRegistryError:
        return ["version_unverified"]
    return []


def _emit(cfg: FlowsConfig, kind: str, payload: dict) -> None:
    """After the commit and its audit rows. A failing stream never undoes a change that is already recorded."""
    try:
        cfg.publish_event(kind, payload)
    except Exception as e:
        log.error(json.dumps({"event": "publish_event_failed", "kind": kind, "error_type": type(e).__name__}))
