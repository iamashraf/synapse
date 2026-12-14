"""Registered connector tools at runtime: state-gated exposure, the egress path, bounded masked results, audit rows."""
import asyncio
import json
import threading
import time
from pathlib import Path

import os

import pytest
from livekit.agents.llm import ChatMessage

from console_fixtures import PW, Env
from fake_llm import call, say
from dataclasses import replace
from session_harness import harness, lost_card_harness
from session_harness import LostCard
from connector_grant import every_connector_granted  # noqa: F401
from synapse.studio.load_agent import load_agent
from synapse.workers.defined_agent import DefinedAgent
from synapse.workers.lines import CONTINUE
from synapse.workers.base import STEP_REFUSED
from synapse.audit.keys import keygen
from synapse.console import audit as audit_module
from synapse.console.audit import JsonlAudit
from synapse.console.tools_api import ToolsConfig, load_connectors
from synapse.egress.proxy import Policy, open_servers
from synapse.guard import mask_display
from synapse.workers import connector_tools, lines
from synapse.workers.common import safe_tool_result
from seeded import CATALOGUE

BODY = "Customer C1001 tier gold. Card on file 4111 1111 1111 1111."
HOST = "crm.example.com"


class World:
    """A fake CRM and the real egress proxy (its resolver pointed at loopback) on a loop in a thread."""

    def __init__(self, allow=True):
        self.hits, self.loop, self.ready = [], asyncio.new_event_loop(), threading.Event()
        self.allow, self.status, self.delay, self.flood, self.sent = allow, "200 OK", 0, False, 0
        self.hosts, self.claim = [], None  # the Host header of each request; a Content-Length to claim, longer than the body sent
        threading.Thread(target=self.loop.run_until_complete, args=(self.main(),), daemon=True).start()
        self.ready.wait(5)

    async def main(self):
        async def crm(r, w):
            line = (await r.readline()).decode()
            while (head := await r.readline()) not in (b"\r\n", b""):
                if head.lower().startswith(b"host:"):
                    self.hosts.append(head.split(b":", 1)[1].strip().decode())
            self.hits.append(line.split()[1])
            body = ("x" * 5000 if "C9999" in line else BODY).encode()
            await asyncio.sleep(self.delay)
            try:
                length = f"Content-Length: {self.claim}\r\n" if self.claim else ""
                w.write(f"HTTP/1.0 {self.status}\r\nContent-Type: text/plain\r\n{length}\r\n".encode() + body)
                for _ in range(500 if self.flood else 0):  # a reply that never ends, as far as the reader is concerned
                    w.write(b"y" * 4096)
                    await w.drain()
                    await asyncio.sleep(0.005)  # paced, so a closed reader is noticed within a few chunks
                    self.sent += 4096
                await w.drain()
            except OSError:
                pass
            w.close()
        self.crm = await asyncio.start_server(crm, "127.0.0.1", 0)
        self.port = self.crm.sockets[0].getsockname()[1]

        async def local(host, port):
            return "127.0.0.1"
        allow = {(HOST, self.port)} if self.allow else {("other.example.com", 443)}
        self.proxy = (await open_servers(Policy(frozenset(allow)), "127.0.0.1", 0, resolver=local))[0]
        self.proxy_port = self.proxy.sockets[0].getsockname()[1]
        self.ready.set()
        await asyncio.Event().wait()


def setup(tmp_path, monkeypatch, allow=True, percent=0, calls="", chain=False, **conn):
    w = World(allow)
    f = tmp_path / "connectors.json"
    # customer data reads the verified caller's own record ({customer}, filled by call-state); only a public lookup takes an id from the model
    shape = ({"path": "/customers/{cid}", "params": {"cid": {"pattern": "C[0-9]{4}", "description": "The customer id."}}}
             if conn.get("data_class") == "public" else {"path": "/customers/{customer}"})
    f.write_text(json.dumps({"connectors": [{"id": "crm", "host": HOST, "port": w.port, "scheme": "http", **shape, "max_bytes": 2000, "timeout": 2,
                                             "description": "A customer's CRM record summary, by customer id.", **conn}]}))
    env = Env(tmp_path, tools=ToolsConfig(load_connectors(f), export=tmp_path / "tools-export.json",
                                          audit_files=(tmp_path / "audit.jsonl", tmp_path / "tools-audit.jsonl"),
                                          audit_chain=(tmp_path / "chain", tmp_path / "keys") if chain else None),
              audit=JsonlAudit(tmp_path / "audit.jsonl", time.time))
    for k, v in {"TOOLS_EXPORT": str(tmp_path / "tools-export.json"), "CONSOLE_CONNECTORS_FILE": str(f),
                 "TOOLS_EGRESS_PROXY": f"127.0.0.1:{w.proxy_port}", "TOOLS_AUDIT_FILE": str(tmp_path / "tools-audit.jsonl"),
                 "TOOLS_AUDIT_JSONL": "1", "TOOLS_CANARY_PERCENT": str(percent), "TOOLS_CANARY_CALLS": calls}.items():
        monkeypatch.setenv(k, v)
    if chain:  # the default sink: the HMAC chain
        keygen(tmp_path / "keys")
        monkeypatch.delenv("TOOLS_AUDIT_JSONL")
        monkeypatch.setenv("TOOLS_AUDIT_DIR", str(tmp_path / "chain"))
        monkeypatch.setenv("TOOLS_AUDIT_KEY_DIR", str(tmp_path / "keys"))
    env.app.state.ctx.users.add_user("bea", PW, "admin")  # a different author from env.admin (any admin may move any tool)
    author = env.session("bea")
    author.post("/api/tools", json={"name": "lookup_crm", "title": "CRM", "connector": "crm"}, headers=author.h)
    return w, env


class _Open:  # a call-state gate that allows (the real one is exercised through the harness below)
    def __init__(self):
        self.results = []

    async def connector_call(self, tool, need, req):
        return {"ok": True, "customer": "C1001"}

    async def connector_result(self, tool, outcome, req):
        self.results.append((tool, outcome))


OPEN = _Open()


def move(env, *verbs):
    for v in verbs:
        assert env.admin.post(f"/api/tools/lookup_crm/{v}", headers=env.admin.h).status_code == 200


def for_call(call_id, client):
    """What the worker offers a call before any step filter (runtime, then offered)."""
    return connector_tools.offered(connector_tools.runtime(call_id, client), call_id)


def offered(call_id="c1"):
    return [t.id for t in for_call(call_id, None)]


def audit_rows(tmp_path):
    p = tmp_path / "tools-audit.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def load_connectors_text(d):
    import tempfile
    from pathlib import Path
    p = Path(tempfile.mkdtemp()) / "c.json"
    p.write_text(json.dumps(d))
    return load_connectors(p)


def run(coro):
    return asyncio.run(coro)


def connector_flows(tmp_path):
    """The harness flows with `main` on a new main_line version whose front and lost_card steps list lookup_crm."""
    import shutil
    from dataclasses import replace
    from session_harness import main_line_flows
    from synapse.flow import lines as flow_lines, store
    root = shutil.copytree(main_line_flows(), tmp_path / "flows")
    text = (root / "main_line" / "v001.yaml").read_text()
    for tools in ("[check_verification]", "[list_cards, request_freeze, recall_memory]"):
        assert text.count(f"tools: {tools}") == 1
        text = text.replace(f"tools: {tools}", f"tools: {tools[:-1]}, lookup_crm]")
    v = store.add_candidate("main_line", text, fmt="yaml", actor="tester", channel="shell", root=root, version="v099",
                            cat=replace(CATALOGUE, connectors=frozenset({"lookup_crm"}))).version
    store.publish("main_line", v, actor="tester", channel="shell", approval=None, reason="test", root=root, cat=CATALOGUE)
    flow_lines.bind("main", "main_line", v, number=None, label="Main line", exposure="public", approval=None,
                    actor="tester", channel="shell", root=root)
    return root


def granted(**k):
    """lost_card with lookup_crm in its definition's connectors."""
    return DefinedAgent(replace(load_agent("lost_card").args[0], connectors=("lookup_crm",)), **k)


def listed(**k):
    """The lost-card agent on a flow step that lists lookup_crm: a connector tool is offered only there."""
    return granted(step=_lost_step("lookup_crm"), **k)


def test_default_stack_offers_nothing(monkeypatch):
    monkeypatch.delenv("TOOLS_EXPORT", raising=False)
    assert for_call("c1", None) == []


def test_only_active_is_offered_canary_only_to_its_share_and_a_draft_cannot_be_called(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    assert offered() == []
    rt = connector_tools.from_env(client=OPEN)
    assert run(rt.call("lookup_crm", "c1", {})) == "That tool is not available."  # draft: refused at call time too
    move(env, "approve")
    assert offered() == [] and run(rt.call("lookup_crm", "c1", {})) == "That tool is not available."
    move(env, "canary")
    assert offered() == []  # canary, no share configured
    monkeypatch.setenv("TOOLS_CANARY_CALLS", "c1")
    assert offered("c1") == ["lookup_crm"] and offered("c2") == []
    monkeypatch.setenv("TOOLS_CANARY_CALLS", "")
    monkeypatch.setenv("TOOLS_CANARY_PERCENT", "100")
    assert offered("c2") == ["lookup_crm"]
    move(env, "activate")
    monkeypatch.setenv("TOOLS_CANARY_PERCENT", "0")
    assert offered("c3") == ["lookup_crm"]
    assert w.hits == []  # nothing reached the connector before the tool was allowed
    assert [r["reason"] for r in audit_rows(tmp_path)].count("tool_inactive") == 2


def test_unreadable_state_hides_the_tool_and_is_audited(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.setenv("TOOLS_EXPORT", str(tmp_path / "missing" / "x.json"))
    assert offered() == []
    assert audit_rows(tmp_path)[-1]["reason"] == "tool_state_unreadable"


def test_call_is_masked_quoted_bounded_validated_and_audited_without_payload(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch, data_class="public", min_tier="unverified")
    move(env, "approve", "canary", "activate")
    rt = connector_tools.from_env(client=OPEN)
    out = run(rt.call("lookup_crm", "c1", {"cid": "C1001"}))
    assert out == safe_tool_result(mask_display(BODY)) and "4111 1111 1111 1111" not in out and "gold" in out
    assert w.hits == ["/customers/C1001"]
    assert run(rt.call("lookup_crm", "c1", {"cid": "C9999"})) == lines.TOOL_UNAVAILABLE  # 5000 bytes > max_bytes 2000
    for bad in ({"cid": "../etc"}, {"cid": "C1001", "x": "y"}, {}):
        assert run(rt.call("lookup_crm", "c1", bad)) == "Those details were not valid for this tool."
    assert len(w.hits) == 2
    rows = audit_rows(tmp_path)
    assert [r["reason"] for r in rows] == ["tool_ok", "tool_failed", "tool_bad_params", "tool_bad_params", "tool_bad_params"]
    assert "gold" not in json.dumps(rows) and "C1001" not in json.dumps(rows)


def test_egress_allow_list_is_the_gate(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch, allow=False)
    move(env, "approve", "canary", "activate")
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert w.hits == []


def test_end_to_end_admin_approves_canary_active_agent_calls_and_reply_is_grounded(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch, percent=100)
    h0 = lost_card_harness(tmp_path / "a", start=listed, responses=[say("hi", "ok")])
    h0.run("hi")
    assert "lookup_crm" not in h0.llm.tools[-1]  # draft: the model is never offered it
    move(env, "approve", "canary", "activate")
    result = safe_tool_result(mask_display(BODY))
    h = lost_card_harness(tmp_path / "b", start=listed, flows_root=connector_flows(tmp_path / "b"), responses=[call("who", "lookup_crm"),
                                                     say(result, "The customer is on the gold tier.")])
    h.run("who")
    assert "lookup_crm" in h.llm.tools[0] and h.tool_outputs() == [result]
    assert "gold tier" in h.assistant_texts()[-1] and w.hits == ["/customers/C1001"]
    assert audit_rows(tmp_path)[-1]["reason"] == "tool_ok"


def active_crm(tmp_path, monkeypatch, **conn):
    tmp_path.mkdir()
    w, env = setup(tmp_path, monkeypatch, percent=100, **conn)
    move(env, "approve", "canary", "activate")
    return w


def ask(tmp_path, verified, n=1, **args):
    h = lost_card_harness(tmp_path, verified=verified, start=listed, flows_root=connector_flows(tmp_path), responses=[call("who", "lookup_crm", **args), say("x", "done")] * n)
    for _ in range(n):  # one tool call per turn
        h.run("who")
    return h


def test_unverified_caller_is_refused_for_personal_data_and_nothing_is_fetched(tmp_path, monkeypatch):
    w = active_crm(tmp_path / "a", monkeypatch, data_class="personal")  # an undeclared min_tier is the same
    h = ask(tmp_path / "h", verified=False)
    assert h.tool_outputs() == [f"Refused: {connector_tools.REFUSED['tool_tier']}. Do not retry; explain to the caller."] and w.hits == []
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_tier"


def test_verified_caller_is_allowed(tmp_path, monkeypatch):
    w = active_crm(tmp_path / "a", monkeypatch)
    h = ask(tmp_path / "h", verified=True)
    assert "gold" in h.tool_outputs()[0] and w.hits == ["/customers/C1001"]


def test_undeclared_connector_is_personal_data_at_strong_verified():
    c = load_connectors_text({"connectors": [{"id": "crm", "host": HOST, "port": 443, "path": "/a/{customer}"}]})["crm"]
    assert (c.data_class, c.min_tier) == ("personal", "strong_verified")
    for bad in ({"data_class": "secret"}, {"min_tier": "root"}, {"min_tier": "unverified"}):  # customer data cannot be declared open
        with pytest.raises(ValueError):
            load_connectors_text({"connectors": [{"id": "crm", "host": HOST, "port": 443, "path": "/a/{customer}", **bad}]})
    assert load_connectors_text({"connectors": [{"id": "p", "host": HOST, "port": 443, "path": "/a", "data_class": "public",
                                                 "min_tier": "unverified"}]})["p"].min_tier == "unverified"


def test_public_connector_declared_open_serves_an_unverified_caller(tmp_path, monkeypatch):
    w = active_crm(tmp_path / "a", monkeypatch, data_class="public", min_tier="unverified")
    ask(tmp_path / "h", verified=False, cid="C1001")
    assert w.hits == ["/customers/C1001"]


def test_per_call_cap_is_enforced_server_side_and_audited(tmp_path, monkeypatch):
    monkeypatch.setenv("CONNECTOR_MAX_CALLS", "2")
    w = active_crm(tmp_path / "a", monkeypatch)
    h = ask(tmp_path / "h", verified=True, n=3)
    assert len(w.hits) == 2 and h.tool_outputs()[-1] == f"Refused: {connector_tools.REFUSED['tool_cap']}. Do not retry; explain to the caller."
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_cap"


def test_audit_dir_is_0700_and_the_file_rotates_by_size(tmp_path):
    a = JsonlAudit(tmp_path / "new" / "audit.jsonl", lambda: 0, max_bytes=300)
    for _ in range(6):
        a.write("worker", "tools.call", "tool:x", "success", call_id="c1", reason="tool_ok")
    assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700
    d = tmp_path / "new"
    assert (d / "audit.jsonl.1").exists() and (d / "audit.jsonl").stat().st_size < 600
    assert "NOT tamper-evident" in audit_module.__doc__


def test_unknown_or_empty_tier_from_the_worker_is_strong_verified(tmp_path):
    h = lost_card_harness(tmp_path, verified=False)
    for need in ("", "bogus"):
        assert h.runner.run(h._real_client.connector_call("lookup_crm", need, "0" * 32)) == {"refused": "tier too low", "code": "tool_tier"}


def test_bad_connector_config_fails_closed_audited_and_does_not_raise(tmp_path, monkeypatch):  # mutant: for_call lets from_env raise
    bad = tmp_path / "c.json"
    bad.write_text("{not json")
    for k, v in {"TOOLS_EXPORT": str(tmp_path / "x.json"), "CONSOLE_CONNECTORS_FILE": str(bad), "TOOLS_AUDIT_FILE": str(tmp_path / "tools-audit.jsonl"), "TOOLS_AUDIT_JSONL": "1"}.items():
        monkeypatch.setenv(k, v)
    assert for_call("c1", None) == []
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", str(tmp_path / "missing.json"))
    assert for_call("c1", None) == []
    rows = audit_rows(tmp_path)
    assert [r["reason"] for r in rows] == ["tool_config_invalid"] * 2 and rows[0]["outcome"] == "refused"
    monkeypatch.setenv("TOOLS_AUDIT_FILE", "/proc/nope/a.jsonl")  # even a dead audit sink does not break the call
    assert for_call("c1", None) == []


def test_unreadable_tools_db_with_dead_audit_sink_hides_tools_and_does_not_raise(tmp_path, monkeypatch):  # mutant: rt.tools outside for_call's try
    ok = tmp_path / "c.json"
    ok.write_text(json.dumps({"connectors": [{"id": "crm", "host": HOST, "port": 9, "scheme": "http", "path": "/c/{customer}", "max_bytes": 2000, "timeout": 2}]}))
    (tmp_path / "db").mkdir()  # a directory is not a readable export
    for k, v in {"TOOLS_EXPORT": str(tmp_path / "db"), "CONSOLE_CONNECTORS_FILE": str(ok), "TOOLS_AUDIT_FILE": "/proc/nope/a.jsonl", "TOOLS_AUDIT_JSONL": "1"}.items():
        monkeypatch.setenv(k, v)
    assert for_call("c1", None) == []
    monkeypatch.setenv("TOOLS_AUDIT_FILE", str(tmp_path / "tools-audit.jsonl"))  # a working sink: still hidden, one audited row
    assert for_call("c1", None) == []
    assert len(audit_rows(tmp_path)) == 1


def test_caller_or_model_supplied_tier_cannot_lower_the_owner_threshold(tmp_path, monkeypatch):  # mutant: args can set need
    w = active_crm(tmp_path / "a", monkeypatch)  # customer_data, strong_verified from the owner file
    seen = []

    class Spy:
        async def connector_call(self, tool, need, req):
            seen.append(need)
            return {"refused": "tier too low"}
    rt = connector_tools.from_env(client=Spy())
    for args in ({"min_tier": "unverified"}, {"need": "unverified"}, {"customer": "C2002"}):
        assert run(rt.call("lookup_crm", "c1", args)) == "Those details were not valid for this tool."  # extra keys never reach the gate
    assert seen == []
    run(rt.call("lookup_crm", "c1", {}))
    assert seen == ["strong_verified"] and w.hits == []


def test_cap_survives_a_call_state_restart(tmp_path):  # mutant: connector_calls not stored
    from synapse.callstate.store import Store
    from tests.test_callstate_ended import call as ended_call
    db = str(tmp_path / "s.db")
    first = Store(db)
    with first.tx():
        first.save_call(ended_call("c1") | {"connector_calls": 4})
    assert Store(db).load_calls()["c1"]["connector_calls"] == 4


def test_cap_is_exactly_five_under_twelve_parallel_calls(tmp_path, monkeypatch):
    w = active_crm(tmp_path / "a", monkeypatch)
    h = lost_card_harness(tmp_path / "h", verified=True, flows_root=connector_flows(tmp_path / "h"))
    async def burst():
        return await asyncio.gather(*[h._real_client.connector_call("lookup_crm", "strong_verified", "0" * 32) for _ in range(12)])
    out = h.runner.run(burst())
    assert sum("refused" not in o for o in out) == 5


# tools-hardening-r: the eight old mutants, each with the test that kills it
def test_canary_share_defaults_to_nobody(tmp_path, monkeypatch):  # mutant: TOOLS_CANARY_PERCENT default 100
    setup(tmp_path, monkeypatch)
    monkeypatch.delenv("TOOLS_CANARY_PERCENT")
    assert connector_tools.from_env(client=OPEN).canary_percent == 0


def test_params_are_url_quoted_into_the_path(tmp_path, monkeypatch):  # mutant: format without quote()
    w, env = setup(tmp_path, monkeypatch, data_class="public", min_tier="unverified", percent=100, params={"cid": {"pattern": "[A-Za-z0-9/?#]+", "description": "The customer id."}})  # an owner regex that lets path characters through
    move(env, "approve", "canary", "activate")
    run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {"cid": "a/b?c#d"}))
    assert w.hits == ["/customers/a%2Fb%3Fc%23d"]


def test_non_200_reply_is_not_shown(tmp_path, monkeypatch):  # mutant: any status accepted
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")
    w.status = "404 Not Found"
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert audit_rows(tmp_path)[-1]["reason"] == "tool_failed"


def test_proxy_refusal_is_not_ignored(tmp_path, monkeypatch):  # mutant: CONNECT status unchecked
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")

    async def rude(r, wr):  # a proxy that says 403 and then talks anyway: only the status line can stop the call
        await r.readuntil(b"\r\n\r\n")
        wr.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        await r.readuntil(b"\r\n\r\n")
        wr.write(b"HTTP/1.0 200 OK\r\n\r\nsecret")
        await wr.drain()
        wr.close()
    srv = asyncio.run_coroutine_threadsafe(asyncio.start_server(rude, "127.0.0.1", 0), w.loop).result(5)
    monkeypatch.setenv("TOOLS_EGRESS_PROXY", f"127.0.0.1:{srv.sockets[0].getsockname()[1]}")
    out = run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {}))
    assert out == lines.TOOL_UNAVAILABLE and audit_rows(tmp_path)[-1]["outcome"] == "error"
def test_slow_connector_times_out(tmp_path, monkeypatch, clock_bound):  # mutant: no wait_for
    w, env = setup(tmp_path, monkeypatch, percent=100, timeout=0.5)
    move(env, "approve", "canary", "activate")
    w.delay = 3
    t = time.monotonic()
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert not clock_bound or time.monotonic() - t < 2


def test_endless_reply_is_cut_off_at_the_cap(tmp_path, monkeypatch):  # mutant: stream cap dropped
    w, env = setup(tmp_path, monkeypatch, percent=100, timeout=5)
    move(env, "approve", "canary", "activate")
    w.flood = True
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert w.sent < 256 * 1024  # the cap is ~10 KB; unbounded, 500 x 4096 (2 MB) goes out inside the 5 s timeout


def test_gate_error_fails_closed(tmp_path, monkeypatch):  # mutant: an exception from call-state lets the call through
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")

    class Down:
        async def connector_call(self, tool, need, req):
            raise OSError("down")

        async def connector_result(self, tool, outcome, req):
            pass
    for client in (Down(), None):
        assert run(connector_tools.from_env(client=client).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert w.hits == [] and [(r["outcome"], r["reason"]) for r in audit_rows(tmp_path)] == [("error", "tool_gate_unavailable")] * 2  # an outage, not a denial


@pytest.mark.parametrize("status,outcome", [("200 OK", "ok"), ("503 Service Unavailable", "unavailable"),
                                            ("500 Internal Server Error", "unavailable"), ("401 Unauthorized", "unavailable"),
                                            ("403 Forbidden", "unavailable"), ("404 Not Found", "ok")])
def test_a_connector_with_no_declared_result_reports_to_the_breaker(tmp_path, monkeypatch, status, outcome):  # no tool skips the breaker
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")
    w.status = status
    client, rt = _Open(), None

    async def go():
        await rt.call("lookup_crm", "c1", {})
        await asyncio.gather(*rt.reports)
    rt = connector_tools.from_env(client=client)
    run(go())
    assert client.results == [("lookup_crm", outcome)]


@pytest.mark.parametrize("reply,reason", [(b"HTTP/1.1", "tool_unavailable"),  # a dropped connection: an outage
                                          (b"HTTP/1.1 200 " + b"x" * 70000, "tool_failed")])
def test_a_proxy_closing_mid_handshake_or_an_oversized_head_is_audited_not_raised(tmp_path, monkeypatch, reply, reason):  # resilience A
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")

    async def rude(r, wr):
        await r.readuntil(b"\r\n\r\n")
        wr.write(reply)  # cut: IncompleteReadError; past the stream limit: LimitOverrunError
        await wr.drain()
        wr.close()
    srv = asyncio.run_coroutine_threadsafe(asyncio.start_server(rude, "127.0.0.1", 0), w.loop).result(5)
    monkeypatch.setenv("TOOLS_EGRESS_PROXY", f"127.0.0.1:{srv.sockets[0].getsockname()[1]}")
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert [(r["outcome"], r["reason"]) for r in audit_rows(tmp_path)] == [("error", reason)]


def test_a_reply_shorter_than_its_content_length_is_an_outage_and_the_host_header_names_the_port(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")
    w.claim = 1000
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE
    assert [(r["outcome"], r["reason"]) for r in audit_rows(tmp_path)][-1] == ("error", "tool_unavailable")
    assert set(w.hosts) == {f"{HOST}:{w.port}"}


def test_audit_write_failure_never_returns_the_reply(tmp_path, monkeypatch):  # mutant: _audit swallows the error
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")
    rt = connector_tools.from_env(client=OPEN)

    class Dead:
        def write(self, *a, **k):
            raise OSError("disk")
    rt.audit = Dead()
    assert run(rt.call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE  # the fixed line, never the reply


def test_canary_percent_is_an_integer_0_to_100(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    for ok, want in (("0", 0), ("5", 5), ("100", 100)):
        monkeypatch.setenv("TOOLS_CANARY_PERCENT", ok)
        assert connector_tools.from_env(client=OPEN).canary_percent == want
    for bad in ("-1", "101", " 5 ", "5.0", "", "abc", "1e1", "+5"):
        monkeypatch.setenv("TOOLS_CANARY_PERCENT", bad)
        with pytest.raises(ValueError):
            connector_tools.from_env(client=OPEN)
        assert for_call("c1", OPEN) == []  # a bad value hides every tool, audited, never raises
    assert audit_rows(tmp_path)[-1]["reason"] == "tool_config_invalid"


@pytest.mark.sqlite_only("a second SQLite connection racing the file's migration")
def test_calls_table_migration_survives_a_concurrent_starter(tmp_path, monkeypatch):  # mutant: check-then-ALTER without a write lock
    import sqlite3
    from synapse.callstate import store as store_module
    db = tmp_path / "s.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE calls(id TEXT PRIMARY KEY, data TEXT)")
    c.commit()
    c.close()
    real, raced = sqlite3.connect, []

    class Racy(sqlite3.Connection):  # after the first column check, a second process adds every column
        def execute(self, sql, *a):
            out = super().execute(sql, *a)
            if sql == "PRAGMA table_info(calls)" and not raced:
                raced.append(1)
                rows = out.fetchall()
                other = real(db, timeout=0.2)
                try:
                    for col in ("caller_sid TEXT", "flow TEXT", "transcript TEXT NOT NULL DEFAULT '[]'", "trace_id TEXT", "ended_reason TEXT",
                                "ended_at REAL", "client TEXT", "caller_joined INT DEFAULT 0", "voice_attempts INT DEFAULT 0", "trace_span TEXT",
                                "channel TEXT NOT NULL DEFAULT 'voice'", "chat_consumed INT NOT NULL DEFAULT 0", "connector_calls INT NOT NULL DEFAULT 0"):
                        other.execute(f"ALTER TABLE calls ADD COLUMN {col}")
                    other.commit()
                except sqlite3.OperationalError:
                    pass  # the starter holds the write lock: the other process waits its turn, which is the fix
                finally:
                    other.close()
                return _Rows(rows)
            return out

    class _Rows(list):
        lastrowid, rowcount, description = None, -1, None  # the cursor parts LockedConn copies
        def fetchall(self):
            return list(self)
        __iter__ = list.__iter__
    monkeypatch.setattr(store_module.sqlite3, "connect", lambda p, **kw: real(p, factory=Racy, **kw))
    store_module.Store(str(db))
    assert {r[1] for r in real(db).execute("PRAGMA table_info(calls)")} >= {"connector_calls", "channel"}


def test_worker_supplied_need_is_ignored_the_owner_file_decides(tmp_path, monkeypatch):  # mutant: body.need trusted again
    w = active_crm(tmp_path / "a", monkeypatch)  # owner file: crm is customer_data at strong_verified
    h = lost_card_harness(tmp_path / "h", verified=False)
    assert h.runner.run(h._real_client.connector_call("lookup_crm", "unverified", "0" * 32)) == {"refused": "tier too low", "code": "tool_tier"}  # a lowered need does not help
    w2 = active_crm(tmp_path / "b", monkeypatch, data_class="public", min_tier="unverified")  # owner file: open to anyone
    h2 = lost_card_harness(tmp_path / "h2", verified=False, flows_root=connector_flows(tmp_path / "h2"))
    assert h2.runner.run(h2._real_client.connector_call("lookup_crm", "strong_verified", "0" * 32)) == {"ok": True}  # a raised need does not hurt either


def test_unknown_tool_or_unreadable_owner_file_is_strong_verified(tmp_path, monkeypatch):
    active_crm(tmp_path / "a", monkeypatch, data_class="public", min_tier="unverified")
    h = lost_card_harness(tmp_path / "h", verified=False)
    assert h.runner.run(h._real_client.connector_call("no_such_tool", "unverified", "0" * 32)) == {"refused": "tier too low", "code": "tool_tier"}
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", str(tmp_path / "missing.json"))
    assert h.runner.run(h._real_client.connector_call("lookup_crm", "unverified", "0" * 32)) == {"refused": "tier too low", "code": "tool_tier"}

# ---- tools-export-r: the worker reads a tools-only export, never the console database ----------------------------------
def export_file(tmp_path):
    return tmp_path / "tools-export.json"


def test_export_holds_only_tool_fields_and_no_user_invite_session_or_csrf_value(tmp_path, monkeypatch):
    import sqlite3
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary", "activate")
    d = json.loads(export_file(tmp_path).read_text())
    assert set(d) == {"exported_at", "tools"} and d["tools"] == [{"name": "lookup_crm", "connector": "crm", "state": "active", "canary_share": 0, "canary_calls": []}]
    db = sqlite3.connect(tmp_path / "console" / "console.sqlite3")
    secrets = []
    for t in ("users", "invites", "sessions"):  # every text value those tables hold (hashes, names, csrf tokens)
        secrets += [v for r in db.execute(f"SELECT * FROM {t}") for v in r if isinstance(v, str) and len(v) >= 4]
    assert env.admin.csrf in secrets and len(secrets) > 5
    raw = export_file(tmp_path).read_text()
    assert not [v for v in secrets if v in raw]
    assert not (tmp_path / "tools-export.json.tmp").exists()


def test_worker_offers_tools_from_the_export_with_the_database_absent(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary", "activate")
    (tmp_path / "console" / "console.sqlite3").rename(tmp_path / "gone")
    assert offered() == ["lookup_crm"]
    monkeypatch.delenv("TOOLS_EXPORT")
    monkeypatch.setenv("TOOLS_DB", str(tmp_path / "gone"))  # the old variable no longer reaches a database
    assert offered() == []


@pytest.mark.parametrize("damage", ["old", "future", "missing", "garbage", "shape"])
def test_stale_or_missing_or_bad_export_fails_closed_and_is_audited(tmp_path, monkeypatch, damage):  # mutant: stale export still served
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary", "activate")
    rt = connector_tools.from_env(client=OPEN)
    assert offered() == ["lookup_crm"]
    f, d = export_file(tmp_path), json.loads(export_file(tmp_path).read_text())
    if damage == "missing":
        f.unlink()
    elif damage == "garbage":
        f.write_text("{nope")
    elif damage == "shape":
        f.write_text(json.dumps({"exported_at": d["exported_at"], "tools": [{"name": "lookup_crm"}]}))
    else:
        f.write_text(json.dumps(d | {"exported_at": d["exported_at"] + (-3600 if damage == "old" else 3600)}))
    assert offered() == []
    assert run(rt.call("lookup_crm", "c1", {})) == "That tool is not available."
    assert w.hits == [] and [r["reason"] for r in audit_rows(tmp_path)].count("tool_state_unreadable") == 2  # the listing and the call


def test_the_console_refreshes_the_export_on_a_timer_so_a_live_console_is_never_stale(tmp_path):
    import time
    from fastapi.testclient import TestClient
    from console_fixtures import Env as E
    env = E(tmp_path, tools=ToolsConfig(export=export_file(tmp_path), export_every=0.05))
    first = json.loads(export_file(tmp_path).read_text())["exported_at"]
    with TestClient(env.app):
        time.sleep(0.4)
    assert json.loads(export_file(tmp_path).read_text())["exported_at"] > first


def test_call_emits_a_tool_span_with_name_outcome_latency_and_no_args_or_result(tmp_path, monkeypatch):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    x = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(x))
    monkeypatch.setattr(trace, "get_tracer", lambda *a, **k: p.get_tracer("t"))
    w, env = setup(tmp_path, monkeypatch, data_class="public", min_tier="unverified")
    move(env, "approve", "canary", "activate")
    rt = connector_tools.from_env(client=OPEN)
    run(rt.call("lookup_crm", "c1", {"cid": "C1001"}))
    run(rt.call("lookup_crm", "c1", {"cid": "C9999"}))  # too large: error
    run(rt.call("lookup_crm", "c1", {"cid": "../x"}))  # refused
    got = [dict(s.attributes) for s in x.get_finished_spans() if s.name == "tool.call"]
    assert [(g["synapse.tool.name"], g["synapse.tool.outcome"]) for g in got] == [
        ("lookup_crm", "ok"), ("lookup_crm", "unavailable"), ("lookup_crm", "refused")]
    assert [g["synapse.tool.reason"] for g in got] == ["tool_ok", "tool_failed", "tool_bad_params"]
    assert all(g["synapse.tool.latency_s"] >= 0 and g["synapse.tool.kind"] == "connector" and not [k for k in g if k.startswith("synapse.tool.") and k not in
                   ("synapse.tool.name", "synapse.tool.outcome", "synapse.tool.latency_s", "synapse.tool.kind", "synapse.tool.reason", "synapse.tool.attempts")] for g in got)
    assert "C1001" not in repr(got) and "gold" not in repr(got)


def age_export(tmp_path, seconds):
    f = tmp_path / "tools-export.json"
    d = json.loads(f.read_text())
    d["exported_at"] = time.time() - seconds
    f.write_text(json.dumps(d))


def test_callstate_refuses_a_stale_export_to_the_floor_and_audits_it(tmp_path, monkeypatch, caplog):  # mutant: stale export still serves the tier
    active_crm(tmp_path / "a", monkeypatch, data_class="public", min_tier="unverified")
    h = lost_card_harness(tmp_path / "h", verified=False, flows_root=connector_flows(tmp_path / "h"))
    assert h.runner.run(h._real_client.connector_call("lookup_crm", "unverified", "0" * 32)) == {"ok": True}  # fresh: open connector serves an unverified caller
    age_export(tmp_path / "a", 200)
    assert h.runner.run(h._real_client.connector_call("lookup_crm", "unverified", "0" * 32)) == {"refused": "tier too low", "code": "tool_tier"}
    age_export(tmp_path / "a", 60)  # inside the 120 s window: still served
    assert h.runner.run(h._real_client.connector_call("lookup_crm", "unverified", "0" * 32)) == {"ok": True}
    assert any("stale" in r.getMessage() for r in caplog.records)


def put_canary(env, share=0, calls=(), name="lookup_crm"):
    return env.admin.put(f"/api/tools/{name}/canary", json={"share": share, "calls": list(calls)}, headers=env.admin.h)


def test_admin_canary_allow_list_and_share_take_effect_on_the_next_call(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary")
    assert offered("c1") == []  # default: none
    assert put_canary(env, calls=["c1"]).status_code == 200
    assert offered("c1") == ["lookup_crm"] and offered("c2") == []
    assert put_canary(env, share=100).status_code == 200
    assert offered("c2") == ["lookup_crm"]
    assert put_canary(env).status_code == 200 and offered("c1") == []  # cleared
    assert env.admin.get("/api/tools/lookup_crm/canary").json() == {"share": 0, "calls": []}


def test_canary_route_is_admin_only_and_validates(tmp_path, monkeypatch):
    _, env = setup(tmp_path, monkeypatch)
    for c in (env.sup, env.agent):
        assert c.put("/api/tools/lookup_crm/canary", json={"share": 5, "calls": []}, headers=c.h).status_code == 403
        assert c.get("/api/tools/lookup_crm/canary").status_code == 403
        assert c.get("/api/tools/lookup_crm/audit").status_code == 403
    for bad in ({"share": True}, {"share": "5"}, {"share": -1}, {"share": 150}, {"share": 5.5}, {"share": 5, "calls": [1]},
                {"share": 5, "calls": ["x" * 65]}, {"share": 5, "calls": ["a b"]}, {"share": 5, "calls": ["c"] * 51}, {"share": 5, "x": 1}):
        assert env.admin.put("/api/tools/lookup_crm/canary", json=bad, headers=env.admin.h).status_code == 422, bad
    assert env.admin.put("/api/tools/nope/canary", json={"share": 5}, headers=env.admin.h).status_code == 404
    assert env.admin.get("/api/tools/lookup_crm/canary").json() == {"share": 0, "calls": []}


def test_audit_trail_has_transitions_canary_and_refusals_but_never_payloads(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    env.admin.post("/api/tools/lookup_crm/activate", headers=env.admin.h)  # refused jump
    move(env, "approve", "canary", "activate")
    put_canary(env, share=10, calls=["c1"])
    rt = connector_tools.from_env(client=OPEN)
    assert "gold" in run(rt.call("lookup_crm", "c1", {}))  # BODY with a secret reaches the model, not the trail
    run(rt.call("lookup_crm", "c1", {"cid": "../bad"}))
    with open(tmp_path / "tools-audit.jsonl", "a") as f:
        f.write(json.dumps({"resource": "tool:lookup_crm", "ts": "9", "payload": "SECRET-PAYLOAD", "call_text": "4111 1111 1111 1111"}) + "\n")
    r = env.admin.get("/api/tools/lookup_crm/audit")
    items = r.json()["items"]
    assert r.status_code == 200 and {i["action"] for i in items} >= {"tools.approve", "tools.canary_set", "tools.call", "tools.activate"}
    assert ("tools.activate", "refused", "transition_refused") in {(i["action"], i["outcome"], i["reason"]) for i in items}
    assert {"tool_ok", "tool_bad_params"} <= {i["reason"] for i in items}
    assert all(set(i) == {"ts", "actor", "action", "outcome", "reason", "call_id"} for i in items)
    raw = json.dumps(r.json())
    assert "SECRET-PAYLOAD" not in raw and "4111" not in raw and "gold" not in raw and "C1001" not in raw
    assert env.admin.get("/api/tools/other/audit").json()["items"] == []


def test_audit_pagination_is_bounded(tmp_path, monkeypatch):
    _, env = setup(tmp_path, monkeypatch)
    for i in range(7):
        put_canary(env, share=i)
    a = env.admin.get("/api/tools/lookup_crm/audit?limit=5").json()
    b = env.admin.get("/api/tools/lookup_crm/audit?limit=5&offset=5").json()
    assert len(a["items"]) == 5 and a["total"] >= 15 and len(b["items"]) == 5 and a["items"][0] != b["items"][0]
    for q in ("limit=101", "limit=0", "offset=-1", "limit=x"):
        assert env.admin.get(f"/api/tools/lookup_crm/audit?{q}").status_code == 422, q


CID = "a" * 32  # the chain's call_id is 32 hex


@pytest.fixture(autouse=True)
def _fresh_chains():
    connector_tools._CHAINS.clear()
    yield
    for c in connector_tools._CHAINS.values():
        c.close()
    connector_tools._CHAINS.clear()


def chain_world(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch, percent=100, chain=True)
    move(env, "approve", "canary", "activate")
    rt = connector_tools.from_env(client=OPEN)
    assert "gold" in run(rt.call("lookup_crm", CID, {}))
    run(rt.call("lookup_crm", CID, {"cid": "../bad"}))
    return w, env


def test_chain_is_the_default_sink_the_route_reads_it_and_the_shape_is_unchanged(tmp_path, monkeypatch):  # mutants: chain write skipped, JSONL flag inverted
    _, env = chain_world(tmp_path, monkeypatch)
    assert not (tmp_path / "tools-audit.jsonl").exists()
    assert list((tmp_path / "chain").rglob("audit-*.jsonl"))
    items = [i for i in env.admin.get("/api/tools/lookup_crm/audit").json()["items"] if i["action"] == "tools.call"]
    assert {(i["outcome"], i["reason"], i["call_id"]) for i in items} == {("success", "tool_ok", CID), ("refused", "tool_bad_params", CID)}
    assert all(set(i) == {"ts", "actor", "action", "outcome", "reason", "call_id"} for i in items)


def test_audit_row_names_a_registered_long_tool_but_refuses_an_unregistered_long_lowercase_name(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, percent=100, chain=True)
    rt = connector_tools.from_env(client=OPEN)
    registered, invented = "a_long_runtime_built_tool_name", "qzxwvutsrponmlkjihgfedcbazxy"
    monkeypatch.setattr(rt, "_read", lambda: {registered: ("active", "crm", 0, [])})
    rt._audit("success", "tool_ok", CID, registered)
    with pytest.raises(connector_tools.Refused):
        rt._audit("refused", "tool_inactive", CID, invented)


def test_tampered_chain_row_makes_the_route_report_it_not_show_it(tmp_path, monkeypatch):  # mutant: verify skipped
    _, env = chain_world(tmp_path, monkeypatch)
    assert env.admin.get("/api/tools/lookup_crm/audit").status_code == 200
    seg = sorted((tmp_path / "chain").rglob("audit-*.jsonl"))[0]
    seg.write_text(seg.read_text().replace("tool_ok", "tool_cap"))
    r = env.admin.get("/api/tools/lookup_crm/audit")
    assert r.status_code == 503 and "audit_chain_broken" in r.text
    assert "tool_cap" not in r.text


def test_write_in_flight_is_not_an_error_but_a_cut_acknowledged_row_still_is(tmp_path, monkeypatch):  # mutants: tail tolerance for all lines, head check dropped
    _, env = chain_world(tmp_path, monkeypatch)
    seg = sorted((tmp_path / "chain").rglob("audit-*.jsonl"))[-1]
    whole = seg.read_bytes()
    seg.write_bytes(whole + b'{"v":1,"seq":99,"ac')  # a row half written by a live worker
    r = env.admin.get("/api/tools/lookup_crm/audit")
    assert r.status_code == 200 and len([i for i in r.json()["items"] if i["action"] == "tools.call"]) == 2
    seg.write_bytes(whole.rsplit(b"\n", 2)[0] + b"\n")  # an acknowledged row removed: chain.head is ahead of the log
    assert env.admin.get("/api/tools/lookup_crm/audit").status_code == 503
    seg.write_bytes(whole.replace(b"tool_ok", b"tool_cap", 1)[:-1])  # the last line's newline gone and a row altered inside
    assert env.admin.get("/api/tools/lookup_crm/audit").status_code == 503


def test_jsonl_flag_keeps_the_demo_sink_and_writes_no_chain(tmp_path, monkeypatch):  # mutant: flag inverted
    setup(tmp_path, monkeypatch)
    assert isinstance(connector_tools.audit_sink(os.environ), JsonlAudit)
    assert not (tmp_path / "chain").exists()


def test_chain_write_failure_never_returns_the_reply_and_a_refusal_row_failure_makes_no_call(tmp_path, monkeypatch):  # mutant: write error swallowed
    w, env = chain_world(tmp_path, monkeypatch)
    rt = connector_tools.from_env(client=OPEN)
    monkeypatch.setattr(rt.audit.chain, "write", lambda e: (_ for _ in ()).throw(OSError("disk")))
    # as with JSONL: the reply is withheld when its row cannot be written; the fixed line instead
    assert run(rt.call("lookup_crm", CID, {})) == lines.TOOL_UNAVAILABLE
    hits = len(w.hits)
    assert run(rt.call("lookup_crm", CID, {"cid": "../bad"})) == lines.TOOL_UNAVAILABLE  # a row written before the fetch: nothing is fetched
    assert len(w.hits) == hits


def test_chain_without_a_key_folder_hides_every_tool(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.delenv("TOOLS_AUDIT_JSONL")
    assert for_call(CID, OPEN) == []


def test_canary_share_is_clamped_and_calls_are_capped_on_the_worker_read(tmp_path, monkeypatch):  # mutants: clamp removed, cap removed
    _, env = setup(tmp_path, monkeypatch)
    export = tmp_path / "tools-export.json"
    d = json.loads(export.read_text())
    d["tools"][0].update(canary_share=500, canary_calls=[f"c{i}" for i in range(500)])
    export.write_text(json.dumps(d))
    _, _, share, calls = connector_tools.from_env(client=OPEN)._read()["lookup_crm"]
    assert share == 100 and len(calls) == 50
    d["tools"][0]["canary_share"] = -7
    export.write_text(json.dumps(d))
    assert connector_tools.from_env(client=OPEN)._read()["lookup_crm"][2] == 0


def test_canary_put_without_a_csrf_token_is_rejected(tmp_path, monkeypatch):  # mutant: CSRF check removed
    _, env = setup(tmp_path, monkeypatch)
    for h in ({}, {"X-CSRF-Token": "wrong"}):
        assert env.admin.put("/api/tools/lookup_crm/canary", json={"share": 5, "calls": []}, headers=h).status_code in (400, 403)
    assert env.admin.get("/api/tools/lookup_crm/canary").json() == {"share": 0, "calls": []}


def test_chain_route_missing_root_is_empty_unreadable_root_is_503(tmp_path, monkeypatch):
    _, env = setup(tmp_path, monkeypatch, chain=True)
    move(env, "approve", "canary", "activate")
    r = env.admin.get("/api/tools/lookup_crm/audit")
    assert r.status_code == 200 and not [i for i in r.json()["items"] if i["action"] == "tools.call"]  # no chain dir yet
    real = Path.stat

    def deny(self, *a, **k):
        if self.name == "chain":
            raise PermissionError(13, "denied")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "stat", deny)
    r = env.admin.get("/api/tools/lookup_crm/audit")
    assert r.status_code == 503 and "audit_chain_unreadable" in r.text


def test_chain_route_missing_root_with_a_bad_key_folder_is_unreadable(tmp_path, monkeypatch):
    _, env = setup(tmp_path, monkeypatch, chain=True)
    for f in (tmp_path / "keys").iterdir():
        f.unlink()
    (tmp_path / "keys" / "junk").write_text("x")
    r = env.admin.get("/api/tools/lookup_crm/audit")
    assert r.status_code == 503 and "audit_chain_unreadable" in r.text


def test_a_canary_tool_allow_listed_mid_call_is_offered_next_turn_and_withdrawn_when_cleared(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary")
    result = safe_tool_result(mask_display(BODY))
    h = lost_card_harness(tmp_path / "h", start=listed, flows_root=connector_flows(tmp_path / "h"), responses=[say("one", "ok"), call("two", "lookup_crm"), say(result, "gold"),
                                                     say("three", "ok")])
    h.run("one")
    assert "lookup_crm" not in h.llm.tools[-1]  # the call opened before the tool was allowed for it
    assert put_canary(env, calls=[h.call_id]).status_code == 200
    h.run("two")
    assert "lookup_crm" in h.llm.tools[-2] and h.tool_outputs() == [result] and w.hits == ["/customers/C1001"]
    assert put_canary(env).status_code == 200  # revoked
    agent, turn_ctx = h.session.current_agent, h.session.history.copy()  # the framework builds the request from this copy
    assert any(i.type == "function_call" and i.name == "lookup_crm" for i in turn_ctx.items)
    h.runner.run(agent.on_user_turn_completed(turn_ctx, ChatMessage(role="user", content=["three"])))
    assert not any(i.type in ("function_call", "function_call_output") and i.name == "lookup_crm" for i in turn_ctx.items)
    h.run("three")
    assert "lookup_crm" not in h.llm.tools[-1] and h.assistant_texts()[-1] == "ok"


def test_an_unchanged_tool_set_keeps_the_same_tool_objects(tmp_path, monkeypatch):  # the tool list is in the cached prompt prefix
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary", "activate")
    h = lost_card_harness(tmp_path / "h", start=listed, responses=[say("one", "ok"), say("two", "ok")])
    h.run("one")
    before = h.session.current_agent.tools
    h.run("two")
    after = h.session.current_agent.tools
    assert "lookup_crm" in h.llm.tools[-1] and [t.id for t in before] == [t.id for t in after]
    assert all(a is b for a, b in zip(before, after))


def test_a_stale_export_mid_call_withdraws_the_tool_next_turn_and_the_turn_completes(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary", "activate")
    h = lost_card_harness(tmp_path / "h", start=listed, responses=[say("one", "ok"), say("two", "still here")])
    h.run("one")
    assert "lookup_crm" in h.llm.tools[-1]
    d = json.loads(export_file(tmp_path).read_text())
    export_file(tmp_path).write_text(json.dumps(d | {"exported_at": d["exported_at"] - 3600}))
    h.run("two")
    assert "lookup_crm" not in h.llm.tools[-1] and h.assistant_texts()[-1] == "still here"
    assert audit_rows(tmp_path)[-1]["reason"] == "tool_state_unreadable"


def test_a_question_handed_back_is_answered_with_the_tools_refreshed_each_turn(tmp_path, monkeypatch):
    # wave 3 interaction: recall + hand-back (answer replaces the "what else" line) with the per-turn connector tool offer
    # the entry agent's definition lists the connector too (no seed does)
    monkeypatch.setattr("synapse.workers.defined_agent.DefinedAgent.connector_grants", lambda self: ("lookup_crm",))
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary")
    ask = "Do you have a note of how I like my letters sent?"
    h = harness(tmp_path / "h", verified=True, channel="chat", engine=True, flows_root=connector_flows(tmp_path), responses=[
        call("one", "transfer", target="lost_card"), say(CONTINUE, "ok"), call(ask, "transfer", target="front_door"),
        say(CONTINUE, "You prefer large-print letters."), say("three", "fine")])
    h.app.state.calls[h.call_id]["record"].recall = ["Fact: Prefers large-print letters"]
    h.run("one")
    assert "lookup_crm" not in h.fake.tools[-1]
    assert put_canary(env, calls=[h.call_id]).status_code == 200  # allowed mid-call
    h.run(ask)
    assert h.assistant_texts()[-1] == "You prefer large-print letters."  # answered by the front door, not the menu line
    assert "lookup_crm" in h.fake.tools[-1]  # the new agent offers it on its first request
    assert put_canary(env).status_code == 200  # revoked
    h.run("three")
    assert "lookup_crm" not in h.fake.tools[-1] and h.assistant_texts()[-1] == "fine"


def _lost_step(*extra):
    from synapse.flow import loader
    lost = loader.load_file(Path(__file__).parent.parent / "flows" / "lost_card_line" / "v002.yaml")[0].steps["lost_card"]
    return lost.model_copy(update={"tools": [*lost.tools, *extra]})


def test_an_active_connector_tool_is_not_offered_on_a_flow_step_that_does_not_list_it(tmp_path, monkeypatch):
    # a tool is used only where it is configured: active in the registry is not enough
    from session_harness import LostCard
    w = active_crm(tmp_path / "a", monkeypatch)
    h = lost_card_harness(tmp_path / "h", start=lambda **k: LostCard(step=_lost_step(), **k), responses=[say("who", "done")])
    h.run("who")
    assert "lookup_crm" not in h.llm.tools[0] and w.hits == []


def test_a_call_with_no_step_gets_no_connector_tools(tmp_path, monkeypatch):
    # no flow, or a flow engine that did not start: no step lists the tool, so it is never offered
    w = active_crm(tmp_path / "a", monkeypatch)
    h = lost_card_harness(tmp_path / "h", responses=[say("who", "done")])
    h.run("who")
    assert "lookup_crm" not in h.llm.tools[0] and w.hits == []


def test_a_connector_tool_a_flow_step_lists_is_offered_only_while_the_registry_allows_it(tmp_path, monkeypatch):
    # the step's list and the registry are two gates: listed and active is offered and runs; listed but canary (not allow-listed) is not
    from session_harness import LostCard
    w = active_crm(tmp_path / "a", monkeypatch)
    h = lost_card_harness(tmp_path / "h", start=listed, flows_root=connector_flows(tmp_path / "h"),
                          responses=[call("who", "lookup_crm"), say("x", "done")])
    h.run("who")
    assert "lookup_crm" in h.llm.tools[0] and "gold" in h.tool_outputs()[0] and w.hits == ["/customers/C1001"]
    (tmp_path / "b").mkdir()
    w2, env = setup(tmp_path / "b", monkeypatch)
    move(env, "approve", "canary")  # share 0, no allow-list
    h2 = lost_card_harness(tmp_path / "h2", start=listed, flows_root=connector_flows(tmp_path / "h2"), responses=[say("who", "done")])
    h2.run("who")
    assert "lookup_crm" not in h2.llm.tools[0] and w2.hits == []


def test_an_allow_listed_canary_tool_does_not_reach_the_model_on_a_flow_step_that_does_not_list_it(tmp_path, monkeypatch):
    # main_line's front step on the flow engine: the step guard filters each request to the step's tools, and renames a call
    # for any other tool to step_refused, so the connector is never reached
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary")
    h = harness(tmp_path / "h", engine=True, verified=True,
                responses=[say("one", "ok"), call("two", "lookup_crm"), say(STEP_REFUSED, "no"), say("three", "ok")])
    h.run("one")
    assert put_canary(env, calls=[h.call_id]).status_code == 200
    h.run("two")
    assert all("lookup_crm" not in t for t in h.fake.tools) and h.tool_outputs() == [STEP_REFUSED] and w.hits == []


def test_the_step_guard_passes_a_registry_tool_only_on_an_agent_step_that_lists_it(tmp_path, monkeypatch):
    from fake_llm import FakeLLM
    from livekit.agents import llm
    from synapse.workers.flow_engine import PositionView, StepGuardLLM
    active_crm(tmp_path / "a", monkeypatch)
    tool = for_call("c1", None)[0]
    view = {"flow": "f", "version": "v1", "sha256": "ab" * 32, "step": "s", "deadline_in": None, "turns": 0, "seq": 0, "effects_done": False}
    graph = {"nodes": [{"id": "s", "agent": "front_door", "tools": ["check_verification"]}], "edges": []}
    inner = FakeLLM([say("hi", "x")] * 3)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="hi")

    async def ask(kind):
        async with StepGuardLLM(inner, lambda: PositionView.from_view({**view, "type": kind}, graph)).chat(chat_ctx=ctx, tools=[tool]) as s:
            async for _ in s:
                pass
    for kind in ("agent", "confirm"):
        asyncio.run(ask(kind))
    graph["nodes"][0]["tools"].append("lookup_crm")
    asyncio.run(ask("agent"))
    assert inner.tools == [[], [], ["lookup_crm"]]  # unlisted: none; a confirm step: call-state runs it, no tools


def test_a_tool_audit_write_never_blocks_the_event_loop_and_a_failed_one_still_refuses(tmp_path):
    export = tmp_path / "tools-export.json"
    export.write_text(json.dumps({"exported_at": time.time(), "tools": []}))  # readable, the tool not in it: tool_inactive
    """A chain write fsyncs twice: it runs on the audit thread while the call's other coroutines go on."""
    released, seen = threading.Event(), []

    class Slow:
        def write(self, *a, **kw):
            seen.append(released.wait(2))  # False: the loop was blocked, so nothing could set it

    async def both():
        async def other():
            released.set()
        await asyncio.gather(rt.call("lookup_crm", "c1", {}), other())
    rt = connector_tools.ConnectorRuntime(str(export), {}, ("127.0.0.1", 0), Slow())
    run(both())
    assert seen == [True]

    class Rows:
        def __init__(self):
            self.rows = []

        def write(self, *a, **kw):
            self.rows.append(kw["reason"])

    async def barge_in():  # the tool call is cancelled while its row waits for the audit thread: the row is still written
        busy = threading.Event()
        pool, loop = connector_tools.audit_pool(), asyncio.get_running_loop()
        pool.submit(busy.wait, 2)
        queued, real = asyncio.Event(), rt._audited

        async def spy(*a):  # set, then the row is handed to the audit thread before the call first waits
            queued.set()
            await real(*a)
        rt._audited = spy
        call = asyncio.create_task(rt.call("lookup_crm", "c1", {}))
        await queued.wait()
        call.cancel()
        await asyncio.wait([call])
        busy.set()
        await loop.run_in_executor(pool, lambda: None)
    rt = connector_tools.ConnectorRuntime(str(export), {}, ("127.0.0.1", 0), Rows())
    run(barge_in())
    assert rt.audit.rows == ["tool_inactive"]

    class Broken:
        def write(self, *a, **kw):
            raise OSError("disk full")
    assert run(connector_tools.ConnectorRuntime(str(export), {}, ("127.0.0.1", 0), Broken()).call("lookup_crm", "c1", {})) == lines.TOOL_UNAVAILABLE  # refused, never unaudited


def test_an_off_step_registered_tool_is_named_in_logs_and_spans_and_a_made_up_one_is_not(tmp_path, monkeypatch):
    from synapse.workers.flow_engine import _tool_label
    export = tmp_path / "tools-export.json"
    export.write_text(json.dumps({"exported_at": time.time(), "tools": [{"name": "lookup_crm", "connector": "crm", "state": "draft"}]}))
    monkeypatch.setenv("TOOLS_EXPORT", str(export))
    assert [_tool_label(n) for n in ("lookup_crm", "list_cards", "pin_4821", None)] == ["lookup_crm", "list_cards", "unknown", "unknown"]
    export.write_text("{")  # unreadable: nothing from it is trusted
    assert _tool_label("lookup_crm") == "unknown"


def test_a_customer_data_path_names_the_server_filled_customer_and_never_a_model_param():
    entry = {"id": "crm", "host": HOST, "port": 443, "path": "/customers/{customer}"}
    section = {"pattern": "[a-z]+", "description": "The section."}
    assert load_connectors_text({"connectors": [entry]})["crm"]
    for bad, why in (({"path": "/customers"}, "a personal path names"),
                     ({"path": "/customers/{cid}", "params": {"cid": section}}, "a personal path names"),
                     ({"params": {"customer": section}}, "never a model param"),
                     ({"data_class": "public", "min_tier": "unverified"}, "names exactly its params"),
                     ({"data_class": "public", "min_tier": "unverified", "params": {"customer": section}}, "never a model param")):
        with pytest.raises(ValueError, match=why):
            load_connectors_text({"connectors": [{**entry, **bad}]})


def test_the_model_cannot_choose_whose_record_is_read(tmp_path, monkeypatch):  # mutant: a model arg fills {customer}
    w = active_crm(tmp_path / "a", monkeypatch)
    spoofs = [{"customer": "C2002"}, {"cid": "C2002"}, {"customer_id": "C2002"}, {}]
    h = lost_card_harness(tmp_path / "h", start=listed, flows_root=connector_flows(tmp_path / "h"),
                          responses=[x for i, a in enumerate(spoofs) for x in (call(f"who{i}", "lookup_crm", **a), say("x", "done"))])
    for i in range(len(spoofs)):
        h.run(f"who{i}")
    assert w.hits == ["/customers/C1001"] and "gold" in h.tool_outputs()[-1]
    assert [r["reason"] for r in audit_rows(tmp_path / "a")] == ["tool_bad_params"] * 3 + ["tool_ok"]


@pytest.mark.parametrize("grant", [{"ok": True}, {"ok": True, "customer": ""}, {"ok": True, "customer": 1001}])
def test_a_customer_data_grant_that_names_no_customer_fetches_nothing(tmp_path, monkeypatch, grant):
    w = active_crm(tmp_path / "a", monkeypatch)

    class Nameless(_Open):
        async def connector_call(self, tool, need, req):
            return grant
    client = Nameless()
    rt = connector_tools.from_env(client=client)

    async def go():
        out = await rt.call("lookup_crm", "c1", {})
        await asyncio.gather(*rt.reports)
        return out
    assert run(go()).startswith("Refused: ") and w.hits == []
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_denied" and client.results == [("lookup_crm", "cancelled")]


def test_the_granted_customer_is_url_quoted_into_the_path(tmp_path, monkeypatch):  # mutant: {customer} formatted without quote()
    w = active_crm(tmp_path / "a", monkeypatch)

    class Odd(_Open):
        async def connector_call(self, tool, need, req):
            return {"ok": True, "customer": "a/b?c"}
    run(connector_tools.from_env(client=Odd()).call("lookup_crm", "c1", {}))
    assert w.hits == ["/customers/a%2Fb%3Fc"]


def test_one_offer_reads_the_export_once_and_a_lookup_writes_no_row(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch, percent=100)
    move(env, "approve", "canary", "activate")
    rt = connector_tools.from_env(client=OPEN)
    reads, orig = [], rt._read
    monkeypatch.setattr(rt, "_read", lambda: reads.append(1) or orig())
    assert len(rt.tools("c1")) == 1 and len(reads) == 1
    assert rt.lookup("lookup_crm", "c1")[0] is not None and audit_rows(tmp_path) == []


def test_a_connector_tool_change_mid_agent_changes_the_prefix_hash(tmp_path, monkeypatch):
    w, env = setup(tmp_path, monkeypatch)
    move(env, "approve", "canary")
    h = lost_card_harness(tmp_path / "h", start=listed, flows_root=connector_flows(tmp_path / "h"), responses=[say("one", "ok"), say("two", "ok")])
    h.run("one")
    before = h.evidence.prefix_sha
    assert before and put_canary(env, calls=[h.call_id]).status_code == 200
    h.run("two")
    assert "lookup_crm" in h.llm.tools[-1] and h.evidence.prefix_sha != before
