"""Tool lifecycle for admins: connectors (owner-registered egress hosts), tools, the state machine and the ground-check.

The OWNER registers connectors in a JSON file from the shell (egress allow-list stays owner-controlled); the console
only reads it at start. Admins list connectors, create tools that attach a registered connector, and move a tool
through draft -> approved -> canary -> active, one audited call per step. The ground-check reads a proposed tool or agent
against pending policy text and writes nothing but an audit row. Built-in catalogue tools are listed as active and read-only.
"""
import asyncio
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, StrictInt, StrictStr

from synapse.audit.keys import KeyRing
from synapse.audit.verify import chain_dirs, segments, verify_dir
from synapse.egress.proxy import parse_connect
from synapse.flow.catalogue import RESERVED
from synapse.flow.model import NAME_ID
from synapse.guard import mask_display, screen
from synapse.tiers import TIERS
from synapse.studio import catalogue
from synapse.studio.blocks.common import check_text
from synapse.tools.spec import Param, ResultField, builtin_specs, publish_problems
from . import store, tools_export
from .auth import Subject, audit, require
from .errors import ApiError

NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
ORDER = ("draft", "approved", "canary", "active")
STEPS = {"approve": "approved", "canary": "canary", "activate": "active"}
CALL_ID = re.compile(r"[\x21-\x7e]{1,64}")
AUDIT_TAIL = 2_000_000
_OUTCOME = {"ok": "success", "deny": "refused", "error": "error", "allow": "success"}
TRAIL_FIELDS = ("ts", "actor", "action", "outcome", "reason", "call_id")  # a whitelist: a row never leaks anything else


@dataclass(frozen=True)
class Connector:
    id: str
    host: str
    port: int
    path: str = "/"
    params: tuple[tuple[str, str], ...] = ()
    scheme: str = "https"
    max_bytes: int = 8192
    timeout: float = 3.0
    data_class: str = "personal"  # "public" or "personal"; anything undeclared is customer data
    min_tier: str = "strong_verified"  # the caller tier this connector's tools need; undeclared is the strictest (fail closed)
    description: str = ""
    typed: tuple[tuple[str, Param], ...] = ()
    result: tuple[tuple[str, ResultField], ...] = ()
    retries: int = 1


_TYPES = ("string", "number", "integer")
_PATH = re.compile(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*")


def _text(v, path: str) -> str:
    if not isinstance(v, str) or (v and check_text(v, path, max_len=300)):
        raise ValueError(f"{path} is one line of plain text, at most 300 characters")
    return v


def _number(v) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))


def _model_name(kind: str, name: str) -> str:
    """Param and result names become pydantic fields: a name BaseModel owns (model_config, json) would be dropped or shadowed."""
    if not NAME.fullmatch(name) or name.startswith("model_") or hasattr(BaseModel, name):
        raise ValueError(f"{kind} {name!r} is a lowercase name not used by pydantic")
    return name


def _param(name: str, v) -> Param:
    """A param must carry its pattern; an unknown key stops start-up, so a typo never drops a bound."""
    _model_name("param", name)
    if not isinstance(v, dict) or not isinstance(v.get("pattern"), str) or set(v) - {"pattern", "type", "description", "minimum", "maximum", "decimals"}:
        raise ValueError(f"param {name} is a regex or {{pattern, type, description, minimum, maximum, decimals}} with a pattern")
    p = Param(v["pattern"], v.get("type", "string"), _text(v.get("description", ""), f"params.{name}.description"),
              v.get("minimum"), v.get("maximum"), v.get("decimals", 4))
    try:
        re.compile(p.pattern)
    except re.error as e:
        raise ValueError(f"param {name}: bad pattern") from e
    if screen(p.pattern).flagged:  # the pattern is sent in the tool schema the model reads
        raise ValueError(f"param {name}: the pattern reads like instructions")
    if p.type not in _TYPES or not (_number(p.minimum) and _number(p.maximum)) or (p.type == "string" and (p.minimum, p.maximum) != (None, None)):
        raise ValueError(f"param {name}: type is string, number or integer; bounds are finite numbers, on number or integer only")
    if None not in (p.minimum, p.maximum) and p.minimum > p.maximum:
        raise ValueError(f"param {name}: minimum is above maximum")
    if type(p.decimals) is not int or not 0 <= p.decimals <= 10:
        raise ValueError(f"param {name}: decimals is 0 to 10")
    return p


def _result(name: str, v) -> ResultField:
    _model_name("result", name)
    if not isinstance(v, dict) or set(v) != {"path", "type"} or not isinstance(v["path"], str) \
            or not _PATH.fullmatch(v["path"]) or v["type"] not in _TYPES:
        raise ValueError(f"result {name} is a name with {{path: dotted keys, type: string, number or integer}}")
    return ResultField(v["path"], v["type"])


CUSTOMER = "customer"  # the server-filled path placeholder of a personal connector


def load_connectors(path: Path | str | None) -> dict[str, Connector]:
    """The owner's file: {"connectors": [{"id", "host", "port"}]}. A bad entry stops start-up: never half a registry."""
    if path is None:
        return {}
    out: dict[str, Connector] = {}
    for e in json.loads(Path(path).read_text())["connectors"]:
        host, port = parse_connect(f"CONNECT {e['host']}:{e['port']} HTTP/1.1".encode())
        if not NAME.fullmatch(e["id"]) or e["id"] in out:
            raise ValueError("connector ids are unique names")
        if str(e.get("method", "GET")).upper() != "GET" or e.get("side_effect", "read") != "read":
            raise ValueError("a connector is a read (GET): a write needs a confirmation and an idempotency key no connector has")
        raw = e.get("params", {})
        typed = tuple(sorted((k, _param(k, v)) for k, v in raw.items()))
        result = tuple(sorted((k, _result(k, v)) for k, v in e.get("result", {}).items()))
        retries = e.get("retries", 1)
        if type(e.get("max_bytes", 8192)) is not int or not 1 <= e.get("max_bytes", 8192) <= 65536:
            raise ValueError("max_bytes is a whole number of bytes from 1 to 65536")
        c = Connector(e["id"], host, port, e.get("path", "/"), tuple((k, p.pattern) for k, p in typed),
                      e.get("scheme", "https"), int(e.get("max_bytes", 8192)), float(e.get("timeout", 3.0)),
                      {"customer_data": "personal"}.get(dc := e.get("data_class", "personal"), dc), e.get("min_tier", "strong_verified"),
                      _text(e.get("description", ""), "description"), typed, result, retries)
        if type(c.retries) is not int or not 0 <= c.retries <= 2 or not 0.5 <= c.timeout <= 30:
            raise ValueError("retries is 0 to 2 and timeout 0.5 to 30 seconds")
        if c.data_class not in ("public", "personal") or c.min_tier not in TIERS or (c.data_class == "personal" and c.min_tier == "unverified"):
            raise ValueError("data_class is public or personal; min_tier a known tier, and customer data needs a verified one")
        server = {CUSTOMER} if c.data_class == "personal" else set()
        if CUSTOMER in {k for k, _ in c.params}:
            raise ValueError("{customer} is filled by call-state with the verified caller's id, never a model param")
        if c.scheme not in ("http", "https") or not c.path.startswith("/") or set(re.findall(r"{(\w+)}", c.path)) != {k for k, _ in c.params} | server:
            raise ValueError("a connector path starts with / and names exactly its params; a personal path names {customer}, "
                             "which call-state fills with the verified caller's id (the model can never pick whose record it reads)")
        out[c.id] = c
    return out

log = logging.getLogger(__name__)


@dataclass
class ToolsConfig:
    connectors: dict[str, Connector] = field(default_factory=dict)
    export: Path | None = None
    export_every: float = 30
    audit_chain: tuple[Path, Path] | None = None
    audit_files: tuple[Path, ...] = ()
    mcp: object | None = None  # httpx.AsyncClient to the MCP gateway (CONSOLE_MCP_URL); None = the gateway is not part of this stack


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


class CanaryIn(_In):
    share: StrictInt = Field(ge=0, le=100)
    calls: list[StrictStr] = Field(default=[], max_length=50)

    @field_validator("calls")
    @classmethod
    def _ids(cls, v):
        if not all(CALL_ID.fullmatch(x) for x in v):
            raise ValueError("call ids are 1-64 printable characters")
        return sorted(set(v))


class GroundIn(_In):
    kind: str = Field(pattern="^(tool|agent)$")
    name: str = Field(max_length=40)
    connector: str | None = Field(None, max_length=40)
    tools: list[str] = Field(default=[], max_length=8)


class ToolItem(BaseModel):
    """One row of the tools list: the response model drops anything else, so the author's id can never leave."""
    name: str
    title: str
    connector: str | None
    state: str
    builtin: bool
    kind: str | None = None
    side_effect: str | None = None
    breaker: str | None = None


class ToolList(BaseModel):
    items: list[ToolItem]


def _row(r) -> dict:  # the author's id (created_by) is audit data and never leaves
    return {"name": r[0], "title": r[1], "connector": r[2], "state": r[3], "builtin": False}


_VERIFIED: dict = {}  # shortcut: grows by one small entry per closed segment ever read, until the console restarts
_PARSED: OrderedDict = OrderedDict()  # sha256 of a closed segment's bytes -> its trail rows, newest read last
_PARSED_LOCK = threading.Lock()
PARSED_MAX = 32  # segments kept parsed; the open tail is always re-read


def _trail_rows(raw: bytes) -> list[tuple]:
    out = []
    for ln in raw.split(b"\n")[:-1]:
        row = json.loads(ln)
        out.append((row.get("resource"), {"ts": row["ts"], "actor": "worker", "action": row["action"], "outcome": _OUTCOME[row["decision"]],
                                          "reason": row["reason"], "call_id": row.get("call_id")}))
    return out


def _chain_iter(root: Path, keys: Path):
    """Yields (resource, trail row) for every row of every worker chain directory under `root`; each is verified, none is shown unverified.
    A write in flight (an unterminated last line) is not an error: the reader skips it."""
    try:
        ring = KeyRing(keys)
        try:
            root.stat()
        except FileNotFoundError:
            return
        for d in chain_dirs(root):
            rep = verify_dir(d, ring, tolerate_tail=True, memo=_VERIFIED)
            if not rep.ok:  # a tampered, cut or forked chain is never shown as a trail
                raise ApiError(503, "audit_chain_broken", "The tool audit trail failed its integrity check.", {"code": rep.error.code})
            segs = segments(d)
            for seg in segs:
                raw = seg.read_bytes()
                if seg == segs[-1]:  # the open segment still grows: parse it every time
                    rows = _trail_rows(raw)
                else:  # a closed one is keyed by its bytes, so an altered segment misses the cache as it misses the verify memo
                    key = hashlib.sha256(raw).digest()
                    with _PARSED_LOCK:  # routes run on threadpool threads
                        rows = _PARSED.get(key)
                        if rows is None:
                            rows = _PARSED[key] = _trail_rows(raw)
                            while len(_PARSED) > PARSED_MAX:
                                _PARSED.popitem(last=False)
                        else:
                            _PARSED.move_to_end(key)
                for res, row in rows:
                    yield res, dict(row)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):  # a verified row of an unexpected shape reads as unreadable, not a 500
        raise ApiError(503, "audit_chain_unreadable", "The tool audit trail cannot be read.") from None


def _chain_rows(root: Path, keys: Path, res: str) -> list:
    return [i for r, i in _chain_iter(root, keys) if r == res]


def tail_cut(files) -> bool:
    """True when `tail_rows` leaves out older rows of a file (it is longer than AUDIT_TAIL)."""
    for f in files:
        try:
            if os.path.getsize(f) > AUDIT_TAIL:
                return True
        except OSError:
            continue
    return False


def tail_rows(files):
    """Yields each JSON object in the last AUDIT_TAIL bytes of each file (a cut first line and bad lines are skipped)."""
    for f in files:
        try:
            with open(f, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - AUDIT_TAIL))
                lines = fh.read().splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                row = json.loads(ln)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


async def breaker_states(client) -> dict[str, str] | None:
    """call-state's {"connector:<id>": state}, or None when it is unset or cannot answer (the page shows "unknown")."""
    if client is None:
        return None
    try:
        got = (await client.breakers()).get("breakers")
    except Exception as e:
        log.warning("breaker states unavailable: %s", type(e).__name__)
        return None
    return got if isinstance(got, dict) else None


def build_router(cfg: ToolsConfig, db: Path, clock=time.time, callstate=None) -> APIRouter:
    r = APIRouter(prefix="/api")

    def publish():
        try:
            if cfg.export:
                tools_export.write(db, cfg.export)
        except (OSError, sqlite3.Error):
            log.error("tools export not written")

    def checklist(ctx, who, action: str, res: str, connector: str | None) -> None:
        """The reliable-tools checklist, at create and at every step: a refusal names each gap and is audited."""
        problems = ["connector: a tool is published only on a registered connector"] if connector not in cfg.connectors \
            else publish_problems(cfg.connectors[connector])
        if problems:
            audit(ctx, who.user.staff_id, action, res, "refused", "tool_config_invalid")
            raise ApiError(422, "tool_checklist_failed", "This tool does not meet the tool checklist yet.", {"problems": problems})

    def tool_row(c, name):
        row = c.execute("SELECT name,title,connector,state,created_by FROM tools WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Nothing was found here.")
        return row

    @r.get("/connectors")
    def list_connectors(_: Subject = Depends(require("tools.read"))):
        return {"items": [{"id": c.id, "host": c.host, "port": c.port} for c in cfg.connectors.values()]}

    @r.get("/mcp/servers")
    async def mcp_servers(_: Subject = Depends(require("tools.read"))):
        """Read-only: servers an operator registered on the gateway (MCP_UPSTREAMS), with their tools. Never an error status."""
        if cfg.mcp is None:
            return {"status": "off", "items": []}
        try:
            got = (await cfg.mcp.get("/servers")).json()["items"]
            items = [{"name": s["name"], "host": s["host"], "reachable": bool(s["reachable"]),
                      "tools": [{"name": t["name"], "description": t["description"]} for t in s["tools"]]} for s in got]
        except Exception:  # noqa: BLE001 transport, status, bad shape: one fixed answer, no upstream text, nothing to log
            return {"status": "unreachable", "items": []}
        return {"status": "ok", "items": items}

    @r.post("/connectors")
    def add_connector(body: ConnectorIn, request: Request, who: Subject = Depends(require("tools.draft"))):
        audit(request.app.state.ctx, who.user.staff_id, "connectors.add", f"connector:{body.id}", "refused", "egress_refused")
        raise ApiError(403, "egress_owner_only", "Connectors are registered by the owner from the shell, not in the console.")

    @r.get("/tools", response_model=ToolList)
    async def list_tools(who: Subject = Depends(require("tools.read"))):
        def read():  # in a thread: the file read may wait
            with store.read(db) as c:
                return [_row(x) for x in c.execute("SELECT name,title,connector,state,created_by FROM tools ORDER BY name")]
        rows = await asyncio.to_thread(read)
        states = await breaker_states(callstate) if rows else None
        for x in rows:
            x.update(kind="connector", side_effect="read",
                     breaker="unknown" if states is None else states.get(f"connector:{x['connector']}", "closed"))
        specs = builtin_specs()
        built = [{"name": i.id, "title": i.title, "connector": None, "state": "active", "builtin": True, "kind": specs[i.id].kind,
                  "side_effect": specs[i.id].side_effect} for i in catalogue.IMPLS]
        return {"items": built + rows}

    @r.post("/tools", status_code=201)
    def create_tool(body: ToolIn, request: Request, who: Subject = Depends(require("tools.draft"))):
        ctx, res = request.app.state.ctx, f"tool:{body.name}"
        if not NAME_ID.fullmatch(body.name) or "_" not in body.name or body.name in RESERVED or catalogue.get(body.name):
            raise ApiError(422, "invalid_name", "Use a new name of lower-case words joined by underscores (like branch_hours), at most 32 characters.")
        if body.connector is not None and body.connector not in cfg.connectors:
            audit(ctx, who.user.staff_id, "tools.create", res, "refused", "egress_refused")
            raise ApiError(403, "connector_not_registered", "Only connectors the owner registered can be attached.")
        if body.connector is not None:  # a draft may wait for its connector; approve and later steps need one
            checklist(ctx, who, "tools.create", res, body.connector)
        audit(ctx, who.user.staff_id, "tools.create", res, "attempt", "ok")
        with store.tx(db) as c:
            if c.execute("SELECT 1 FROM tools WHERE name=?", (body.name,)).fetchone():
                raise ApiError(409, "conflict", "A tool with this name exists.")
            c.execute("INSERT INTO tools(name,title,connector,state,created_by,created_at) VALUES(?,?,?,'draft',?,?)", (body.name, body.title, body.connector, who.user.staff_id, clock()))
        publish()
        audit(ctx, who.user.staff_id, "tools.create", res, "success", "ok")
        return {"name": body.name, "state": "draft"}

    def step(verb: str):
        to = STEPS[verb]

        @r.post(f"/tools/{{name}}/{verb}")
        def move(name: str, request: Request, who: Subject = Depends(require("tools.transition"))):
            ctx, res, action = request.app.state.ctx, f"tool:{name}", f"tools.{verb}"
            audit(ctx, who.user.staff_id, action, res, "attempt", "ok")
            with store.tx(db) as c:
                row = tool_row(c, name) if NAME.fullmatch(name) else None
                state = row and row[3]
                if state is None or ORDER.index(state) + 1 != ORDER.index(to):
                    audit(ctx, who.user.staff_id, action, res, "refused", "transition_refused")
                    raise ApiError(409, "illegal_transition", f"A {state} tool cannot move to {to}.") if state else \
                        ApiError(404, "not_found", "Nothing was found here.")
                checklist(ctx, who, action, res, row[2])
                c.execute("UPDATE tools SET state=? WHERE name=? AND state=?", (to, name, state))
            publish()
            audit(ctx, who.user.staff_id, action, res, "success", "ok")
            return {"name": name, "state": to}
        return move

    for verb in STEPS:
        step(verb)

    @r.get("/tools/{name}/canary")
    def get_canary(name: str, _: Subject = Depends(require("tools.read"))):
        with store.read(db) as c:
            row = c.execute("SELECT canary_share,canary_calls FROM tools WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Nothing was found here.")
        return {"share": row[0], "calls": json.loads(row[1])}

    @r.put("/tools/{name}/canary")
    def set_canary(name: str, body: CanaryIn, request: Request, who: Subject = Depends(require("tools.transition"))):
        ctx, res = request.app.state.ctx, f"tool:{name}"
        audit(ctx, who.user.staff_id, "tools.canary_set", res, "attempt", "ok")
        with store.tx(db) as c:
            row = tool_row(c, name)
            if row[3] not in ("approved", "canary"):
                audit(ctx, who.user.staff_id, "tools.canary_set", res, "refused", "transition_refused")
                raise ApiError(409, "illegal_transition", f"A {row[3]} tool takes no canary share.")
            c.execute("UPDATE tools SET canary_share=?, canary_calls=? WHERE name=?", (body.share, json.dumps(body.calls), name))
        publish()
        audit(ctx, who.user.staff_id, "tools.canary_set", res, "success", "ok")
        return {"share": body.share, "calls": body.calls}

    @r.get("/tools/{name}/audit")
    def tool_audit(name: str, request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=10000),
                   _: Subject = Depends(require("tools.read"))):
        """Newest first: ids, codes, times and actor only (a whitelist of fields), never a payload or call text."""
        res, items = f"tool:{name}", []
        for row in tail_rows(cfg.audit_files):
            if row.get("resource") == res:
                items.append({k: row.get(k) for k in TRAIL_FIELDS})
        if cfg.audit_chain:
            items += _chain_rows(*cfg.audit_chain, res)
        items.sort(key=lambda x: str(x["ts"]), reverse=True)
        return {"items": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}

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
        ok = not reasons
        audit(request.app.state.ctx, who.user.staff_id, "tools.ground_check", f"{body.kind}:{body.name}", "success",
              "ground_pass" if ok else "ground_fail")
        return {"ok": ok, "reasons": reasons}

    r.publish = publish
    return r
