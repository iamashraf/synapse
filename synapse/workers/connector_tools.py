"""Registered HTTP connector tools at runtime: the agent sees a tool only while the console's registry says it may.

State (the console's tools-only export file, read-only): active -> every call, canary -> only calls in the admin's stored allow-list or share (PUT /api/tools/{name}/canary)
or in TOOLS_CANARY_CALLS / the TOOLS_CANARY_PERCENT share (default none), draft/approved/unknown/unreadable -> hidden, and refused again at call time. The request goes through the
egress proxy (CONNECT, so its allow-list is the gate); the URL comes from the owner's connector file, the model fills only
validated {names}. Reply size and time are bounded; text is masked, screened and quoted before the model sees it.
Every call first goes to call-state's connector_call gate (the caller's tier against the connector's owner-declared min_tier,
default strong_verified, and the per-call cap); a refusal never reaches the connector. The audit trail is the HMAC chain (TOOLS_AUDIT_DIR, one chain directory per worker process, keys in TOOLS_AUDIT_KEY_DIR);
the JSONL file (not tamper-evident, demo only, TOOLS_AUDIT_JSONL=1) is the fallback; keep both on a persistent 0700 volume. Unset TOOLS_EXPORT or CONSOLE_CONNECTORS_FILE: nothing is offered (the default stack)."""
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
from synapse.tools.spec import check_params, connector_spec, shape, text_result
from synapse.tracing import emit_span
from synapse.workers import lines
from synapse.workers.common import safe_tool_result

log = logging.getLogger(__name__)
HEAD_MAX = 8192
EXPORT_MAX_AGE = 120  # seconds; the console refreshes every 30, so an older file means a dead console
AUDIT_DEFAULT = "/var/lib/synapse/tools-audit/tools-audit.jsonl"
AUDIT_DIR_DEFAULT = "/var/lib/synapse/tools-audit/chain"  # the per-worker chain segment; keys come from TOOLS_AUDIT_KEY_DIR (no default)
# call-state's connector_call refusals, matched exactly: anything else is tool_denied
GATE_REASONS = {"call cap reached": "tool_cap", "tier too low": "tool_tier", "tier too low: needs voice_verified": "tool_tier",
                "tier too low: needs strong_verified": "tool_tier", "not in step": "tool_not_in_step", "no flow": "tool_no_flow",
                "breaker open": "tool_breaker_open"}
# what the model is told for a typed tool's refusal: a fixed phrase per reason code, never call-state's own words
REFUSED = {"tool_tier": "the caller is not verified enough for this", "tool_cap": "this call has used all its lookups",
           "tool_not_in_step": "this tool is not part of the current step", "tool_no_flow": "this tool needs a call step",
           "tool_denied": "not allowed now"}
BAD_PARAMS = "Those details were not valid for this tool."
_AUDIT_OUTCOME = {"ok": "success", "refused": "refused", "unavailable": "error", "unknown": "error"}
_DECISION = {"success": "ok", "refused": "deny", "error": "error"}
_CHAINS: dict[tuple[str, int], Chain] = {}  # one open Chain per (root, process); a forked child must not reuse the parent's
_POOLS: dict[int, ThreadPoolExecutor] = {}  # per process, for the same reason


def audit_pool() -> ThreadPoolExecutor:
    """The process's one audit writer thread: rows keep their order, and the event loop never waits on a write's fsyncs."""
    if (pool := _POOLS.get(os.getpid())) is None:
        pool = _POOLS[os.getpid()] = ThreadPoolExecutor(1, thread_name_prefix="audit")
    return pool


class ChainAudit:
    """Writes the JsonlAudit call shape onto the HMAC chain. Any failure raises: the caller refuses the call."""

    def __init__(self, chain: Chain):
        self.chain = chain

    def write(self, actor, action, resource, outcome, call_id=None, reason=None) -> None:
        rule = "P-TURN" if action.startswith("turn.") else "P-TOOL"  # the worker's turn faults share this sink
        self.chain.write(AuditEvent(kind="outcome", action=action, decision=_DECISION[outcome], rule_id=rule, reason=reason or "ok",
                                    subject=SubjectRef(), call_id=call_id, resource=resource))


def audit_sink(env):
    """JSONL only behind TOOLS_AUDIT_JSONL=1 (demo); otherwise the chain. A missing key folder raises: no sink, no tools."""
    if env.get("TOOLS_AUDIT_JSONL") == "1":
        return JsonlAudit(env.get("TOOLS_AUDIT_FILE", AUDIT_DEFAULT), time.time, int(env.get("TOOLS_AUDIT_MAX_BYTES", "10000000")))
    d = env.get("TOOLS_AUDIT_DIR", AUDIT_DIR_DEFAULT)
    if (d, os.getpid()) not in _CHAINS:
        if not env.get("TOOLS_AUDIT_KEY_DIR"):
            raise ValueError("TOOLS_AUDIT_KEY_DIR is required unless TOOLS_AUDIT_JSONL=1")
        # each process writes its own chain directory (a chain is single-writer): a concurrent job process never meets a lock, and
        # the console reads and verifies every directory under the root. A new name per process: a restart never re-opens a dead one.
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
        self.reports: set[asyncio.Future] = set()  # breaker reports in flight

    def _audit(self, outcome, reason, call_id, tool):
        try:
            self.audit.write("worker", "tools.call", f"tool:{tool}", outcome, call_id=call_id, reason=reason)
        except Exception as e:  # the row is lost, the call is not made: never an unaudited call
            log.error("tool audit unavailable: %s", type(e).__name__)
            raise Refused("tool_failed") from None

    async def _audited(self, outcome, reason, call_id, tool):
        """_audit on the audit thread; its Refused still reaches the caller (fail closed). Shielded: a barge-in that cancels
        the call never cancels its queued row."""
        await asyncio.shield(asyncio.get_running_loop().run_in_executor(audit_pool(), self._audit, outcome, reason, call_id, tool))

    def visible(self, name: str, call_id: str) -> Connector | None:
        """The connector behind `name` if this call may use the tool now. Any doubt (unreadable state) hides it, audited."""
        try:
            row = self._read().get(name)
        except ExportError:
            self._audit("refused", "tool_state_unreadable", call_id, name)
            return None
        if row is None or row[1] not in self.connectors:
            return None
        state = row[0]
        if state == "canary":
            share = max(self.canary_percent, row[2])  # the owner's env and the admin's stored setting both apply
            in_share = int(hashlib.sha256(f"{call_id}:{name}".encode()).hexdigest(), 16) % 100 < share
            state = "active" if call_id in self.canary_calls or call_id in row[3] or in_share else state
        return self.connectors[row[1]] if state == "active" else None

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

    def names(self) -> list[str]:
        return [n for n, (s, *_) in self._read().items() if s in ("canary", "active")]

    async def call(self, name: str, call_id: str, args: dict, context: RunContext | None = None) -> str:
        """The model's text for one logical call. A typed tool that is unavailable says TOOL_UNAVAILABLE and stops the turn
        when it has a context (a live session); without one (a direct call) it returns that line as text."""
        t0, span = time.perf_counter(), {"synapse.tool.outcome": "error"}  # codes only: never args or result
        try:
            conn = self.visible(name, call_id)
            if conn is not None and conn.is_typed:
                return await self._typed(name, call_id, conn, args, context, span)
            text, span["synapse.tool.outcome"], span["synapse.tool.reason"] = await self._call(name, call_id, args, conn, context)
            return text
        except Refused as e:  # the audit sink failed: no unaudited result reaches the model, the caller gets the fixed line
            span.update({"synapse.tool.outcome": "error", "synapse.tool.reason": e.reason})
            return self._unavailable(name, call_id, e.reason, context)
        finally:
            emit_span("tool.call", {"synapse.tool.name": name, "synapse.tool.kind": "connector", **span,
                                    "synapse.tool.latency_s": round(time.perf_counter() - t0, 3)}, call_id)

    async def _typed(self, name: str, call_id: str, conn: Connector, args, context: RunContext | None, span: dict) -> str:
        spec = connector_spec(name, conn)
        if (params := check_params(spec, conn, args)) is None:  # nothing is coerced: "40.7" for a number is refused here
            await self._audited("refused", "tool_bad_params", call_id, name)
            span.update({"synapse.tool.outcome": "refused", "synapse.tool.reason": "tool_bad_params"})
            return BAD_PARAMS
        path = conn.path.format(**{k: quote(v, safe="") for k, v in params.items()})

        granted = asking = False

        async def gate() -> str | None:  # once per logical call; a raise is an outage (the runner's tool_gate_unavailable)
            nonlocal granted, asking
            asking = True  # a cancel from here on may leave a grant in call-state that only this call can release
            g = await self.client.connector_call(name, conn.min_tier)
            asking = False
            if "refused" in g:
                return GATE_REASONS.get(g["refused"], "tool_denied")
            granted = True
            return None

        async def attempt(_budget: float) -> bytes:  # the runner bounds each attempt
            return await self._fetch(conn, path)

        parse = (lambda b: shape(spec, b)) if spec.output else text_result
        out, cancelled = None, False
        try:
            async with _filler(context):  # left before TOOL_UNAVAILABLE is said, so the two never overlap
                out = await run_tool(spec, gate=gate, attempt=attempt, parse=parse)
        except asyncio.CancelledError:  # a caller barge-in: nothing is said, and the breaker counts nothing
            cancelled = True
            raise
        finally:  # one report per allowed gate; a cancel releases the grant (and a probe's slot) without a verdict
            if granted or (cancelled and asking):  # only a transient fault counts against the breaker (a 404 means the host answered)
                self._report(name, "cancelled" if cancelled else
                             "unavailable" if out is None or out.reason == "tool_unavailable" else "ok")
        await self._audited(_AUDIT_OUTCOME[out.status], out.reason, call_id, name)
        span.update({"synapse.tool.outcome": out.status, "synapse.tool.reason": out.reason, "synapse.tool.attempts": out.attempts})
        if out.status == "ok":
            if isinstance(out.data, str):
                return safe_tool_result(mask_display(out.data))
            masked = out.data.model_copy(update={k: mask_display(v) for k, v in out.data if isinstance(v, str)})
            return safe_tool_result(masked.model_dump_json())
        if out.status == "refused":
            return f"Refused: {REFUSED.get(out.reason, REFUSED['tool_denied'])}. Do not retry; explain to the caller."
        return self._unavailable(name, call_id, out.reason, context)

    def _unavailable(self, name: str, call_id: str, reason: str, context: RunContext | None) -> str:
        """TOOL_UNAVAILABLE: said with the offer of a person and the turn stopped in a live session; the line as text without one.
        Writes no audit row (a failed sink lands here)."""
        if context is None:
            return lines.TOOL_UNAVAILABLE
        log.warning("call %s: tool_unavailable tool=%s reason=%s", call_id, name, reason)  # codes only
        ln = context.userdata.lines
        # errors never end a call: where this agent can hand over (request_human), a person is offered; a "yes" uses that tool
        offer = any(t.id == "request_human" for t in getattr(context.session.current_agent, "tools", ()))
        context.session.say(f"{ln.TOOL_UNAVAILABLE} {ln.HUMAN_OFFER}" if offer else ln.TOOL_UNAVAILABLE)
        raise StopResponse()

    def _report(self, name: str, outcome: str) -> None:
        """In the background: the turn never waits on the report. The task is held until it ends."""
        t = asyncio.ensure_future(self.client.connector_result(name, outcome))
        self.reports.add(t)
        t.add_done_callback(self.reports.discard)

    async def _call(self, name: str, call_id: str, args: dict, conn: Connector | None, context: RunContext | None = None) -> tuple[str, str, str]:
        if conn is None:
            await self._audited("refused", "tool_inactive", call_id, name)
            return "That tool is not available.", "refused", "tool_inactive"
        want = dict(conn.params)
        if set(args) != set(want) or not all(isinstance(v, str) and re.fullmatch(want[k], v) for k, v in args.items()):
            await self._audited("refused", "tool_bad_params", call_id, name)
            return BAD_PARAMS, "refused", "tool_bad_params"
        async with _filler(context):  # the gate and the fetch: a slow call gets the fixed filler line
            try:  # call-state decides tier and cap; the tier floor is conn.min_tier, read from the owner's file at start-up, never from args; no client or no answer is a refusal (fail closed)
                gate = await self.client.connector_call(name, conn.min_tier)
            except Exception:  # an outage, not a policy refusal: audited as such
                await self._audited("error", "tool_gate_unavailable", call_id, name)
                return "That tool is not available.", "error", "tool_gate_unavailable"
            if "refused" in gate:
                why = GATE_REASONS.get(gate["refused"], "tool_denied")
                await self._audited("refused", why, call_id, name)
                return "That tool is not available.", "refused", why
            path = conn.path.format(**{k: quote(v, safe="") for k, v in args.items()})
            try:
                body = await asyncio.wait_for(self._fetch(conn, path), conn.timeout)
            except Exception as e:  # any fetch fault (a proxy closing mid-handshake raises IncompleteReadError) still gets its row
                log.warning("tool %s: fetch failed %s", name, type(e).__name__)
                await self._audited("error", "tool_failed", call_id, name)
                return "The lookup did not work.", "error", "tool_failed"
        await self._audited("success", "tool_ok", call_id, name)
        return safe_tool_result(mask_display(body.decode("utf-8", "replace"))), "success", "tool_ok"

    async def _fetch(self, c: Connector, path: str) -> bytes:
        """The body of a 200. Retryable on a connect error, a dropped connection and 502/503/504 (from the proxy or the host);
        Fatal for any other status, egress refused, a reply too large or malformed."""
        try:
            r, w = await asyncio.open_connection(*self.proxy)
        except OSError:
            raise Retryable("connect") from None
        try:
            w.write(f"CONNECT {c.host}:{c.port} HTTP/1.1\r\nHost: {c.host}:{c.port}\r\n\r\n".encode())
            head = await r.readuntil(b"\r\n\r\n")
            if not head.startswith((b"HTTP/1.1 200", b"HTTP/1.0 200")):
                _status(head)
                raise Fatal("egress")  # the proxy's allow-list said no
            if c.scheme == "https":
                from synapse.tls.files import public_context
                await w.start_tls(public_context(), server_hostname=c.host)
            w.write(f"GET {path} HTTP/1.0\r\nHost: {c.host}\r\nAccept: text/plain, application/json\r\nConnection: close\r\n\r\n".encode())
            data = b""
            while chunk := await r.read(4096):
                data += chunk
                if len(data) > HEAD_MAX + c.max_bytes:
                    raise Fatal("too_large")
            head, sep, body = data.partition(b"\r\n\r\n")
            if sep and not head.startswith((b"HTTP/1.0 200", b"HTTP/1.1 200")):
                _status(head)
                raise Fatal("http_status")
            if not sep or len(body) > c.max_bytes:
                raise Fatal("bad_reply")
            return body
        except ConnectionError:  # reset or aborted mid-request
            raise Retryable("dropped") from None
        finally:
            w.close()

    def _runner(self, name: str, call_id: str):
        async def run(raw_arguments: dict, context: RunContext) -> str:  # livekit passes the RunContext by this annotation
            return await self.call(name, call_id, raw_arguments, context)
        return run

    def tools(self, call_id: str) -> list:
        out = []
        try:
            names = self.names()
        except ExportError:  # unreadable or old export: nothing is offered
            self._audit("refused", "tool_state_unreadable", call_id, "*")
            return []
        for n in names:
            if (c := self.visible(n, call_id)) is None:
                continue
            if c.is_typed:  # raw_schema, never strict: check_params validates the arguments
                try:
                    params = connector_spec(n, c).input.model_json_schema()
                except ValueError:  # pydantic's ValidationError too: a name the rule refuses hides this tool only, audited by name
                    log.error("connector tool %s skipped: invalid entry", n)
                    self._audit("refused", "tool_config_invalid", call_id, n)
                    continue
                schema = {"name": n, "description": c.description or f"Registered connector tool {n}.", "parameters": params}
            else:
                schema = {"name": n, "description": f"Registered connector tool {n}.",
                          "parameters": {"type": "object", "additionalProperties": False, "required": [k for k, _ in c.params],
                                         "properties": {k: {"type": "string"} for k, _ in c.params}}}

            out.append(function_tool(self._runner(n, call_id), raw_schema=schema))
        return out


def _filler(context: RunContext | None):
    """The agents' slow-call filler (base.SynapseAgent.checking) for a live session; nothing for a direct call."""
    if context is None:
        return contextlib.nullcontext()
    from synapse.workers.base import SynapseAgent  # lazy: base imports this module's callers
    return SynapseAgent.checking(context)


def _status(head: bytes) -> None:
    """Raise Retryable for a 502, 503 or 504 status line; return otherwise."""
    if head[9:12] in (b"502", b"503", b"504"):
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
    except Exception:
        pass  # the log line above is what is left


def runtime(call_id: str, client) -> ConnectorRuntime | None:
    """The runtime an agent keeps for its call; None when unconfigured or on a bad owner config or env (audited, never raises)."""
    try:
        return from_env(client=client)
    except Exception as e:
        _disabled(call_id, e)
        return None


def offered(rt: ConnectorRuntime | None, call_id: str) -> list:
    """The tools this call may use now, from the registry's current state (a local file, no network). Never raises: any
    failure (an unreadable export with a dead audit sink) offers none, audited, and the service keeps running."""
    if rt is None:
        return []
    try:
        return rt.tools(call_id)
    except Exception as e:
        _disabled(call_id, e)
        return []
