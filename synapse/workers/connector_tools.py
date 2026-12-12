"""Registered HTTP connector tools at runtime: the agent sees a tool only while the console's registry says it may.

State (the console's tools-only export file, read-only): active -> every call, canary -> only calls in the admin's stored
allow-list or share or in TOOLS_CANARY_CALLS / the TOOLS_CANARY_PERCENT share (default none), anything else -> hidden, and
refused again at call time. The request goes through the egress proxy (CONNECT, so its allow-list is the gate); the model
fills only validated {names}. Reply size and time are bounded; text is masked, screened and quoted before the model sees it.
Every call first goes to call-state's connector_call gate (tier against the connector's min_tier, and the per-call cap); a
refusal never reaches the connector. The audit trail is the HMAC chain (TOOLS_AUDIT_DIR, TOOLS_AUDIT_KEY_DIR); the JSONL
file (not tamper-evident, TOOLS_AUDIT_JSONL=1) is the fallback; keep both on a persistent 0700 volume. Unset TOOLS_EXPORT or
CONSOLE_CONNECTORS_FILE: nothing is offered."""
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from livekit.agents import RunContext, StopResponse, function_tool

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.console.audit import JsonlAudit
from synapse.console.tools_api import Connector, load_connectors
from synapse.guard import mask_display
from synapse.tools.runner import Fatal, Retryable, run as run_tool
from synapse.tools.spec import check_params, connector_spec, publish_problems, shape, text_result
from synapse.tracing import emit_span, set_public_connector_tools
from synapse.workers import lines
from synapse.workers.common import safe_tool_result

log = logging.getLogger(__name__)
HEAD_MAX = 8192
EXPORT_MAX_AGE = 120  # seconds
AUDIT_DEFAULT = "/var/lib/synapse/tools-audit/tools-audit.jsonl"
AUDIT_DIR_DEFAULT = "/var/lib/synapse/tools-audit/chain"
# call-state's connector_call refusals by their words, for a call-state that sends no code: anything else is tool_denied
# shortcut: serves a rolling deploy where workers run before call-state; delete it and the fallback once call-state always sends `code`
GATE_REASONS = {"call cap reached": "tool_cap", "tier too low": "tool_tier", "tier too low: needs voice_verified": "tool_tier",
                "tier too low: needs strong_verified": "tool_tier", "not in step": "tool_not_in_step", "no flow": "tool_no_flow",
                "breaker open": "tool_breaker_open"}
# a fixed phrase per reason code, never call-state's own words
REFUSED = {"tool_tier": "the caller is not verified enough for this", "tool_cap": "this call has used all its lookups",
           "tool_not_in_step": "this tool is not part of the current step", "tool_no_flow": "this tool needs a call step",
           "tool_denied": "not allowed now"}
BAD_PARAMS = "Those details were not valid for this tool."
_AUDIT_OUTCOME = {"ok": "success", "refused": "refused", "unavailable": "error", "unknown": "error"}
_DECISION = {"success": "ok", "refused": "deny", "error": "error"}
_CHAINS: dict[tuple[str, int], Chain] = {}  # a forked child must not reuse the parent's
_POOLS: dict[int, ThreadPoolExecutor] = {}


def audit_pool() -> ThreadPoolExecutor:
    """The process's one audit writer thread: rows keep their order, and the event loop never waits on a write's fsyncs."""
    if (pool := _POOLS.get(os.getpid())) is None:
        pool = _POOLS[os.getpid()] = ThreadPoolExecutor(1, thread_name_prefix="audit")
    return pool


class ChainAudit:
    """Writes the JsonlAudit call shape onto the HMAC chain. Any failure raises: the caller refuses the call."""

    def __init__(self, chain: Chain):
        self.chain = chain

    def write(self, actor, action, resource, outcome, call_id=None, reason=None, known=frozenset()) -> None:
        rule = "P-TURN" if action.startswith("turn.") else "P-MEM" if action.startswith("memory.") else "P-TOOL"
        self.chain.write(AuditEvent(kind="outcome", action=action, decision=_DECISION[outcome], rule_id=rule, reason=reason or "ok",
                                    subject=SubjectRef(), call_id=call_id, resource=resource), known)


def audit_sink(env):
    """JSONL only behind TOOLS_AUDIT_JSONL=1 (demo); otherwise the chain. A missing key folder raises: no sink, no tools."""
    if env.get("TOOLS_AUDIT_JSONL") == "1":
        return JsonlAudit(env.get("TOOLS_AUDIT_FILE", AUDIT_DEFAULT), time.time, int(env.get("TOOLS_AUDIT_MAX_BYTES", "10000000")))
    d = env.get("TOOLS_AUDIT_DIR", AUDIT_DIR_DEFAULT)
    if (d, os.getpid()) not in _CHAINS:
        if not env.get("TOOLS_AUDIT_KEY_DIR"):
            raise ValueError("TOOLS_AUDIT_KEY_DIR is required unless TOOLS_AUDIT_JSONL=1")
        # a chain is single-writer: each process writes its own directory, under a new name
        c = Chain("tools-worker", Path(d) / f"w-{os.getpid()}-{uuid.uuid4().hex[:8]}", KeyRing(Path(env["TOOLS_AUDIT_KEY_DIR"])))
        c.open()
        _CHAINS[(d, os.getpid())] = c
    return ChainAudit(_CHAINS[(d, os.getpid())])


class ExportError(Exception):
    pass


class Refused(Exception):
    def __init__(self, reason: str):
        self.reason = reason


class ConnectorRuntime:
    def __init__(self, export, connectors: dict[str, Connector], proxy: tuple[str, int], audit, canary_calls=(), canary_percent=0, client=None,
                 max_age=EXPORT_MAX_AGE):
        self.export, self.max_age, self.connectors, self.proxy, self.audit, self.client = export, max_age, connectors, proxy, audit, client
        self.canary_calls, self.canary_percent = set(canary_calls), canary_percent
        self.reports: set[asyncio.Future] = set()

    def _audit(self, outcome, reason, call_id, tool):
        try:
            try:
                known = frozenset(self._read())  # the registry: only a name the export lists is exempt from the secret scan
            except ExportError:
                known = frozenset()
            self.audit.write("worker", "tools.call", f"tool:{tool}", outcome, call_id=call_id, reason=reason, known=known)
        except Exception as e:  # never an unaudited call
            log.error("tool audit unavailable: %s", type(e).__name__)
            raise Refused("tool_failed") from None

    async def _audited(self, outcome, reason, call_id, tool):
        """_audit on the audit thread; its Refused still reaches the caller (fail closed). Shielded: a barge-in that cancels
        the call never cancels its queued row."""
        await asyncio.shield(asyncio.get_running_loop().run_in_executor(audit_pool(), self._audit, outcome, reason, call_id, tool))

    def lookup(self, name: str, call_id: str, rows: dict | None = None) -> tuple[Connector | None, str | None]:
        """(the connector behind `name` if this call may use the tool now, the audit reason when a doubt hid it). Writes no row:
        the caller writes it, on the audit thread, so rows keep their order. `rows`: one read of the export, shared by a pass."""
        try:
            row = (rows if rows is not None else self._read()).get(name)
        except ExportError:
            return None, "tool_state_unreadable"
        if row is None or row[1] not in self.connectors:
            return None, None
        state = row[0]
        if state == "canary":
            share = max(self.canary_percent, row[2])
            in_share = int(hashlib.sha256(f"{call_id}:{name}".encode()).hexdigest(), 16) % 100 < share
            state = "active" if call_id in self.canary_calls or call_id in row[3] or in_share else state
        if state != "active":
            return None, None
        if publish_problems(conn := self.connectors[row[1]]):  # the owner file changed after publish: the checklist still holds
            return None, "tool_config_invalid"
        return conn, None

    def _read(self) -> dict[str, tuple[str, str, int, list]]:
        """name -> (state, connector, canary share, canary call ids) from the export; a missing, malformed or old file raises ExportError (fail closed)."""
        try:
            d = json.loads(Path(self.export).read_text())
            age = time.time() - float(d["exported_at"])
            out = {t["name"]: (t["state"], t["connector"], min(100, max(0, int(t.get("canary_share", 0)))), list(t.get("canary_calls", []))[:50]) for t in d["tools"]}
        except (OSError, ValueError, KeyError, TypeError):
            raise ExportError from None
        if not -5 <= age <= self.max_age:
            raise ExportError
        return out

    async def call(self, name: str, call_id: str, args: dict, context: RunContext | None = None) -> str:
        """The model's text for one logical call. A tool that is unavailable says TOOL_UNAVAILABLE and stops the turn
        when it has a context (a live session); without one (a direct call) it returns that line as text."""
        t0, span = time.perf_counter(), {"synapse.tool.outcome": "error"}  # codes only: never args or result
        try:
            conn, why = await asyncio.to_thread(self.lookup, name, call_id)
            if conn is None:
                if why:
                    await self._audited("refused", why, call_id, name)
                await self._audited("refused", "tool_inactive", call_id, name)
                span.update({"synapse.tool.outcome": "refused", "synapse.tool.reason": "tool_inactive"})
                return "That tool is not available."
            return await self._run(name, call_id, conn, args, context, span)
        except Refused as e:  # no unaudited result reaches the model
            span.update({"synapse.tool.outcome": "error", "synapse.tool.reason": e.reason})
            return self._unavailable(name, call_id, e.reason, context)
        finally:
            seconds = round(time.perf_counter() - t0, 3)
            emit_span("tool.call", {"synapse.tool.name": name, "synapse.tool.kind": "connector", **span,
                                    "synapse.tool.latency_s": seconds}, call_id)
            if (ev := getattr(getattr(context, "userdata", None), "evidence", None)) is not None:  # the turn's Explain timing
                ev.tool(name, seconds, span.get("synapse.tool.attempts"), args=args if isinstance(args, dict) else None,
                        outcome=span.get("synapse.tool.outcome"))

    async def _run(self, name: str, call_id: str, conn: Connector, args, context: RunContext | None, span: dict) -> str:
        spec = connector_spec(name, conn)
        if (params := check_params(spec, conn, args)) is None:
            await self._audited("refused", "tool_bad_params", call_id, name)
            span.update({"synapse.tool.outcome": "refused", "synapse.tool.reason": "tool_bad_params"})
            return BAD_PARAMS
        filled = {k: quote(v, safe="") for k, v in params.items()}
        path = None

        granted = asking = denied = False
        req = uuid.uuid4().hex

        async def gate() -> str | None:
            nonlocal granted, asking, path, denied
            asking = True  # a cancel or a lost answer from here on may leave a grant in call-state that only this call can release
            g = await self.client.connector_call(name, conn.min_tier, req)
            asking = False
            if "refused" in g:
                code = g.get("code")
                return code if code in GATE_REASONS.values() else GATE_REASONS.get(g["refused"], "tool_denied")  # the words only for a call-state that sends no code yet
            granted = True
            # whose record: the verified caller call-state named in the grant, never an id the model typed
            who = g.get("customer") if conn.data_class == "personal" else None
            if conn.data_class == "personal" and not (isinstance(who, str) and who):
                denied = True  # nothing fetched: the grant is handed back as cancelled, never counted
                return "tool_denied"
            path = conn.path.format(**filled, **({"customer": quote(who, safe="")} if who else {}))
            return None

        rejected = False

        async def attempt(_budget: float) -> bytes:
            nonlocal rejected
            try:
                return await self._fetch(conn, path)
            except Fatal as e:
                rejected = e.reason == "auth"  # dead credentials fail every call: the breaker counts them, unlike a 404 or a refused egress
                raise

        parse = (lambda b: shape(spec, b)) if spec.output else (lambda b: text_result(b, spec.data_class == "public"))
        out, cancelled = None, False
        try:
            async with _filler(context):
                out = await run_tool(spec, gate=gate, attempt=attempt, parse=parse)
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            if granted or asking:
                self._report(name, req, "cancelled" if cancelled or not granted or denied else
                             "unavailable" if out is None or out.reason == "tool_unavailable" or rejected else "ok")
        await self._audited(_AUDIT_OUTCOME[out.status], out.reason, call_id, name)
        span.update({"synapse.tool.outcome": out.status, "synapse.tool.reason": out.reason, "synapse.tool.attempts": out.attempts})
        if out.status == "ok":
            if isinstance(out.data, str):
                return safe_tool_result(mask_display(out.data))
            # strings only: mask_display withholds every bare number
            masked = out.data.model_copy(update={k: mask_display(v) for k, v in out.data if isinstance(v, str)})
            # customer data: the whole JSON as well, so a number field (a card or account number) is withheld too
            text = masked.model_dump_json()
            return safe_tool_result(mask_display(text) if spec.data_class == "personal" else text)
        if out.status == "refused":
            return f"Refused: {REFUSED.get(out.reason, REFUSED['tool_denied'])}. Do not retry; explain to the caller."
        return self._unavailable(name, call_id, out.reason, context)

    def _unavailable(self, name: str, call_id: str, reason: str, context: RunContext | None) -> str:
        """TOOL_UNAVAILABLE: said with the offer of a person and the turn stopped in a live session; the line as text without one.
        Writes no audit row."""
        if context is None:
            return lines.TOOL_UNAVAILABLE
        log.warning("call %s: tool_unavailable tool=%s reason=%s", call_id, name, reason)
        ln = context.userdata.lines
        offer = any(t.id == "request_human" for t in getattr(context.session.current_agent, "tools", ()))
        context.session.say(f"{ln.TOOL_UNAVAILABLE} {ln.HUMAN_OFFER}" if offer else ln.TOOL_UNAVAILABLE)
        raise StopResponse()

    def _report(self, name: str, req: str, outcome: str) -> None:
        """In the background: the turn never waits on the report. The task is held until it ends."""
        if self.client is None:
            return
        t = asyncio.ensure_future(self.client.connector_result(name, outcome, req))
        self.reports.add(t)
        t.add_done_callback(self.reports.discard)

    async def _fetch(self, c: Connector, path: str) -> bytes:
        """The body of a 200. Retryable on a connect error, a dropped connection and 500/502/503/504; Fatal for any other status
        ("auth" for a 401 or 403), egress refused, a reply too large or malformed."""
        try:
            r, w = await asyncio.open_connection(*self.proxy)
        except OSError:
            raise Retryable("connect") from None
        try:
            w.write(f"CONNECT {c.host}:{c.port} HTTP/1.1\r\nHost: {c.host}:{c.port}\r\n\r\n".encode())
            head = await r.readuntil(b"\r\n\r\n")
            if not head.startswith((b"HTTP/1.1 200", b"HTTP/1.0 200")):
                _status(head)
                raise Fatal("egress")
            if c.scheme == "https":
                from synapse.tls.files import public_context
                await w.start_tls(public_context(), server_hostname=c.host)
            default = 443 if c.scheme == "https" else 80
            host = c.host if c.port == default else f"{c.host}:{c.port}"
            w.write(f"GET {path} HTTP/1.0\r\nHost: {host}\r\nAccept: text/plain, application/json\r\nConnection: close\r\n\r\n".encode())
            data = bytearray()
            while chunk := await r.read(4096):
                data += chunk
                if len(data) > HEAD_MAX + c.max_bytes:
                    raise Fatal("too_large")
            head, sep, body = bytes(data).partition(b"\r\n\r\n")
            if not sep:
                raise Retryable("dropped")
            if not head.startswith((b"HTTP/1.0 200", b"HTTP/1.1 200")):
                _status(head)
                raise Fatal("auth" if head[9:12] in (b"401", b"403") else "http_status")
            if len(body) > c.max_bytes:
                raise Fatal("bad_reply")
            if (m := re.search(rb"(?im)^content-length:\s*(\d+)\s*$", head)) and len(body) < int(m.group(1)):
                raise Retryable("dropped")  # the connection closed before the whole body came
            return body
        except (ConnectionError, asyncio.IncompleteReadError):
            raise Retryable("dropped") from None
        finally:
            w.close()
            with contextlib.suppress(OSError):
                await w.wait_closed()

    def _runner(self, name: str, call_id: str):
        async def run(raw_arguments: dict, context: RunContext) -> str:
            return await self.call(name, call_id, raw_arguments, context)
        return run

    def tools(self, call_id: str) -> list:
        """The offer; it also tells the trace exporter which offered tools are public, so only their results leave."""
        out, public = [], []
        set_public_connector_tools(())  # process-wide, and a job process holds one call: the last offer made is the live one
        try:
            rows = self._read()
        except ExportError:
            self._audit("refused", "tool_state_unreadable", call_id, "*")
            return []
        for n in [n for n, (st, *_) in rows.items() if st in ("canary", "active")]:
            c, why = self.lookup(n, call_id, rows)
            if why:
                self._audit("refused", why, call_id, n)
            if c is None:
                continue
            try:
                params = connector_spec(n, c).input.model_json_schema()
            except ValueError:
                log.error("connector tool %s skipped: invalid entry", n)
                self._audit("refused", "tool_config_invalid", call_id, n)
                continue
            schema = {"name": n, "description": c.description, "parameters": params}
            out.append(function_tool(self._runner(n, call_id), raw_schema=schema))
            if c.data_class == "public":
                public.append(n)
        set_public_connector_tools(public)
        return out


def registered(name: str | None, env=os.environ) -> bool:
    """Whether `name` is a tool in the console's export, in any state (admin data, never model text). Any doubt: False."""
    try:
        return any(t["name"] == name for t in json.loads(Path(env["TOOLS_EXPORT"]).read_text())["tools"])
    except (KeyError, OSError, ValueError, TypeError):
        return False


def _filler(context: RunContext | None):
    """The agents' slow-call filler (base.SynapseAgent.checking) for a live session; nothing for a direct call."""
    if context is None:
        return contextlib.nullcontext()
    from synapse.workers.base import SynapseAgent
    return SynapseAgent.checking(context)


def _status(head: bytes) -> None:
    """Raise Retryable for a 500, 502, 503 or 504 status line (the connector is failing: the breaker must see it); return otherwise."""
    if head[9:12] in (b"500", b"502", b"503", b"504"):
        raise Retryable(head[9:12].decode())


def canary_percent(raw: str) -> int:
    """A plain integer 0-100: anything else (-1, 101, ' 5 ', '5.0') is a config error, so offered hides every tool."""
    if not re.fullmatch(r"[0-9]{1,3}", raw) or int(raw) > 100:
        raise ValueError("TOOLS_CANARY_PERCENT is an integer from 0 to 100")
    return int(raw)


def from_env(env=os.environ, client=None) -> ConnectorRuntime | None:
    if not (env.get("TOOLS_EXPORT") and env.get("CONSOLE_CONNECTORS_FILE")):
        return None
    host, _, port = env.get("TOOLS_EGRESS_PROXY", "egress:3128").rpartition(":")
    return ConnectorRuntime(env["TOOLS_EXPORT"], load_connectors(env["CONSOLE_CONNECTORS_FILE"]), (host, int(port)),
                            audit_sink(env),
                            [x for x in env.get("TOOLS_CANARY_CALLS", "").split(",") if x], canary_percent(env.get("TOOLS_CANARY_PERCENT", "0")), client,
                            int(env.get("TOOLS_EXPORT_MAX_AGE", EXPORT_MAX_AGE)))


def _disabled(call_id: str, e: Exception) -> None:
    log.error("connector tools disabled: %s", type(e).__name__)
    try:
        audit_sink(os.environ).write("worker", "tools.call", "tool:*", "refused", call_id=call_id, reason="tool_config_invalid")
    except Exception as e:
        log.error("connector tools: the refusal audit row was not written: %s", type(e).__name__)


def runtime(call_id: str, client) -> ConnectorRuntime | None:
    """The runtime an agent keeps for its call; None when unconfigured or on a bad owner config or env (audited, never raises)."""
    try:
        return from_env(client=client)
    except Exception as e:
        _disabled(call_id, e)
        return None


def offered(rt: ConnectorRuntime | None, call_id: str) -> list:
    """The tools this call may use now, from the registry's current state. Never raises: any failure offers none, audited."""
    if rt is None:
        return []
    try:
        return rt.tools(call_id)
    except Exception as e:
        _disabled(call_id, e)
        return []
