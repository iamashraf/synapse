"""Tool lifecycle for admins: connectors (owner-registered egress hosts), tools, the state machine and the ground-check.

The OWNER registers connectors in a JSON file from the shell (egress allow-list stays owner-controlled); the console
only reads it at start. Admins list connectors, create tools that attach a registered connector, and move a tool
through draft -> approved -> canary -> active, one audited call per step. The ground-check reads a proposed tool or agent
against pending policy text and writes nothing but an audit row. Built-in catalogue tools are listed as active and read-only.
"""
import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from synapse.egress.proxy import parse_connect
from synapse.guard import mask_display
from synapse.specialists import TIERS
from synapse.studio import catalogue
from . import store, tools_export
from .auth import Subject, audit, require
from .errors import ApiError

NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
ORDER = ("draft", "approved", "canary", "active")
STEPS = {"approve": "approved", "canary": "canary", "activate": "active"}  # route -> the state it moves to
_DENY = re.compile(r"deny (tool|connector) ([a-z][a-z0-9_]{0,39})")


@dataclass(frozen=True)
class Connector:
    id: str
    host: str
    port: int
    path: str = "/"  # URL template, e.g. "/customers/{cid}": the OWNER's; the model only fills the {names}
    params: tuple[tuple[str, str], ...] = ()  # (name, regex the whole value must match)
    scheme: str = "https"
    max_bytes: int = 8192
    timeout: float = 3.0
    data_class: str = "customer_data"  # "public" or "customer_data"; anything undeclared is customer data
    min_tier: str = "strong_verified"  # the caller tier this connector's tools need; undeclared is the strictest (fail closed)


def load_connectors(path: Path | str | None) -> dict[str, Connector]:
    """The owner's file: {"connectors": [{"id", "host", "port"}]}. A bad entry stops start-up: never half a registry."""
    if path is None:
        return {}
    out: dict[str, Connector] = {}
    for e in json.loads(Path(path).read_text())["connectors"]:
        host, port = parse_connect(f"CONNECT {e['host']}:{e['port']} HTTP/1.1".encode())  # the egress proxy's own host rules
        if not NAME.fullmatch(e["id"]) or e["id"] in out:
            raise ValueError("connector ids are unique names")
        c = Connector(e["id"], host, port, e.get("path", "/"), tuple(sorted(e.get("params", {}).items())),
                      e.get("scheme", "https"), int(e.get("max_bytes", 8192)), float(e.get("timeout", 3.0)),
                      e.get("data_class", "customer_data"), e.get("min_tier", "strong_verified"))
        if c.data_class not in ("public", "customer_data") or c.min_tier not in TIERS or (c.data_class == "customer_data" and c.min_tier == "unverified"):
            raise ValueError("data_class is public or customer_data; min_tier a known tier, and customer data needs a verified one")
        if c.scheme not in ("http", "https") or not c.path.startswith("/") or set(re.findall(r"{(\w+)}", c.path)) != {k for k, _ in c.params}:
            raise ValueError("a connector path starts with / and names exactly its params")
        out[c.id] = c
    return out

log = logging.getLogger(__name__)


@dataclass
class ToolsConfig:
    connectors: dict[str, Connector] = field(default_factory=dict)
    export: Path | None = None  # where the tools-only export for the worker is written (None: none)
    export_every: float = 30  # seconds between refreshes, so the worker's age check sees a live console


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolIn(_In):
    name: str = Field(max_length=40)
    title: str = Field(min_length=1, max_length=60)
    connector: str | None = Field(None, max_length=40)


class ConnectorIn(_In):  # what an admin might try: the route exists only to refuse it, audited
    id: str = Field(max_length=40)
    host: str = Field(max_length=253)
    port: int


class GroundIn(_In):
    kind: str = Field(pattern="^(tool|agent)$")
    name: str = Field(max_length=40)
    connector: str | None = Field(None, max_length=40)  # a proposed tool's connector (a stored tool's own is used when it exists)
    tools: list[str] = Field(default=[], max_length=8)  # an agent's granted tools
    policy_text: str = Field(max_length=8000)


def _row(r) -> dict:
    return {"name": r[0], "title": r[1], "connector": r[2], "state": r[3], "builtin": False}


def build_router(cfg: ToolsConfig, db: Path, clock=time.time) -> APIRouter:
    r = APIRouter(prefix="/api")

    def publish():
        try:
            if cfg.export:
                tools_export.write(db, cfg.export)
        except (OSError, sqlite3.Error):  # the state change stands; a missing or old export hides tools from the worker, and the timer retries
            log.error("tools export not written")

    def tool_row(c, name):
        row = c.execute("SELECT name,title,connector,state FROM tools WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Nothing was found here.")
        return row

    @r.get("/connectors")
    def list_connectors(_: Subject = Depends(require("tools.read"))):
        return {"items": [{"id": c.id, "host": c.host, "port": c.port} for c in cfg.connectors.values()]}

    @r.post("/connectors")
    def add_connector(body: ConnectorIn, request: Request, who: Subject = Depends(require("tools.draft"))):
        audit(request.app.state.ctx, who.user.id, "connectors.add", f"connector:{body.id}", "refused", "egress_refused")
        raise ApiError(403, "egress_owner_only", "Connectors are registered by the owner from the shell, not in the console.")

    @r.get("/tools")
    def list_tools(_: Subject = Depends(require("tools.read"))):
        with store.tx(db) as c:
            rows = [_row(x) for x in c.execute("SELECT name,title,connector,state FROM tools ORDER BY name")]
        built = [{"name": i.id, "title": i.title, "connector": None, "state": "active", "builtin": True} for i in catalogue.IMPLS]
        return {"items": built + rows}

    @r.post("/tools", status_code=201)
    def create_tool(body: ToolIn, request: Request, who: Subject = Depends(require("tools.draft"))):
        ctx, res = request.app.state.ctx, f"tool:{body.name}"
        if not NAME.fullmatch(body.name) or catalogue.get(body.name):
            raise ApiError(422, "invalid_name", "Use a new lower-case name.")
        if body.connector is not None and body.connector not in cfg.connectors:
            audit(ctx, who.user.id, "tools.create", res, "refused", "egress_refused")
            raise ApiError(403, "connector_not_registered", "Only connectors the owner registered can be attached.")
        audit(ctx, who.user.id, "tools.create", res, "attempt", "ok")
        with store.tx(db) as c:
            if c.execute("SELECT 1 FROM tools WHERE name=?", (body.name,)).fetchone():
                raise ApiError(409, "conflict", "A tool with this name exists.")
            c.execute("INSERT INTO tools VALUES(?,?,?,'draft',?,?)", (body.name, body.title, body.connector, who.user.id, clock()))
        publish()
        audit(ctx, who.user.id, "tools.create", res, "success", "ok")
        return {"name": body.name, "state": "draft"}

    def step(verb: str):
        to = STEPS[verb]

        @r.post(f"/tools/{{name}}/{verb}")
        def move(name: str, request: Request, who: Subject = Depends(require("tools.transition"))):
            ctx, res, action = request.app.state.ctx, f"tool:{name}", f"tools.{verb}"
            audit(ctx, who.user.id, action, res, "attempt", "ok")
            with store.tx(db) as c:
                state = tool_row(c, name)[3] if NAME.fullmatch(name) else None
                if state is None or ORDER.index(state) + 1 != ORDER.index(to):  # exactly one step forward, never a jump
                    audit(ctx, who.user.id, action, res, "refused", "transition_refused")
                    raise ApiError(409, "illegal_transition", f"A {state} tool cannot move to {to}.") if state else \
                        ApiError(404, "not_found", "Nothing was found here.")
                c.execute("UPDATE tools SET state=? WHERE name=? AND state=?", (to, name, state))
            publish()
            audit(ctx, who.user.id, action, res, "success", "ok")
            return {"name": name, "state": to}
        return move

    for verb in STEPS:
        step(verb)

    @r.post("/ground-check")
    def ground_check(body: GroundIn, request: Request, who: Subject = Depends(require("tools.draft"))):
        """Pass or fail with reasons. Reads only: no state changes, whatever the answer."""
        with store.tx(db) as c:
            stored = {x[0]: x[2] for x in c.execute("SELECT name,title,connector FROM tools")}
        proposed = {body.name: body.connector if body.connector else stored.get(body.name)} if body.kind == "tool" else \
            {n: stored.get(n) for n in body.tools}
        reasons = []
        for n, conn in proposed.items():
            if conn is not None and conn not in cfg.connectors:
                reasons.append({"code": "connector_unregistered", "subject": n, "line": ""})
        for line in body.policy_text.splitlines():
            m = _DENY.fullmatch(line.strip())
            if not m:
                continue
            hit = [n for n, conn in proposed.items() if (n if m[1] == "tool" else conn) == m[2]]
            reasons += [{"code": f"denied_{m[1]}", "subject": n, "line": mask_display(line.strip())} for n in hit]
        ok = not reasons
        audit(request.app.state.ctx, who.user.id, "tools.ground_check", f"{body.kind}:{body.name}", "success",
              "ground_pass" if ok else "ground_fail")
        return {"ok": ok, "reasons": reasons}

    r.publish = publish
    return r
