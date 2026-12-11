"""Typed connector tools: the runner behind the adapter (typed input, declared result fields, read-only retry, TOOL_UNAVAILABLE)."""
import asyncio
import json
import threading
import time

import httpx
import pytest
from fake_llm import call, say
from session_harness import harness, lost_card_harness

from console_fixtures import PW, Env
from connector_grant import every_connector_granted  # noqa: F401
from synapse.console.audit import JsonlAudit
from synapse.console.tools_api import ToolsConfig, load_connectors
from synapse.egress.proxy import Policy, open_servers
from synapse.workers import connector_tools, lines
from test_connector_tools import OPEN, audit_rows, connector_flows, listed, move, run

HOST = "crm.example.com"
OK = json.dumps({"customer": {"tier": "gold", "name": "Bea card 4111 1111 1111 1111", "visits": 7}, "secret": "s3cr3t-token"})


class World:
    """A fake JSON host behind the real egress proxy. `replies` is a list of (status, body), one per request; the last repeats."""

    def __init__(self, *replies):
        self.replies, self.hits, self.loop, self.ready = list(replies) or [("200 OK", OK)], [], asyncio.new_event_loop(), threading.Event()
        self.delay = 0
        threading.Thread(target=self.loop.run_until_complete, args=(self.main(),), daemon=True).start()
        self.ready.wait(5)

    async def main(self):
        async def host(r, w):
            line = (await r.readline()).decode()
            while (await r.readline()) not in (b"\r\n", b""):
                pass
            self.hits.append(line.split()[1])
            status, body = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            await asyncio.sleep(self.delay)
            w.write(f"HTTP/1.0 {status}\r\nContent-Type: application/json\r\n\r\n{body}".encode())
            await w.drain()
            w.close()
        self.srv = await asyncio.start_server(host, "127.0.0.1", 0)
        self.port = self.srv.sockets[0].getsockname()[1]

        async def local(h, p):
            return "127.0.0.1"
        self.proxy = (await open_servers(Policy(frozenset({(HOST, self.port)})), "127.0.0.1", 0, resolver=local))[0]
        self.proxy_port = self.proxy.sockets[0].getsockname()[1]
        self.ready.set()
        await asyncio.Event().wait()


def setup(tmp_path, monkeypatch, *replies, **conn):
    """A typed, active lookup_crm tool on the fake host; returns the world."""
    tmp_path.mkdir(exist_ok=True)
    w = World(*replies)
    f = tmp_path / "connectors.json"
    entry = {"id": "crm", "host": HOST, "port": w.port, "scheme": "http", "path": "/customers/{cid}", "max_bytes": 2000, "timeout": 2,
             "data_class": "public", "min_tier": "unverified", "description": "Look up a customer's tier.",
             "params": {"cid": {"pattern": "C[0-9]{4}", "description": "The customer id."}},
             "result": {"tier": {"path": "customer.tier", "type": "string"}, "name": {"path": "customer.name", "type": "string"},
                        "visits": {"path": "customer.visits", "type": "integer"}}, **conn}
    f.write_text(json.dumps({"connectors": [entry]}))
    env = Env(tmp_path, tools=ToolsConfig(load_connectors(f), export=tmp_path / "tools-export.json"),
              audit=JsonlAudit(tmp_path / "audit.jsonl", time.time))
    for k, v in {"TOOLS_EXPORT": str(tmp_path / "tools-export.json"), "CONSOLE_CONNECTORS_FILE": str(f),
                 "TOOLS_EGRESS_PROXY": f"127.0.0.1:{w.proxy_port}", "TOOLS_AUDIT_FILE": str(tmp_path / "tools-audit.jsonl"),
                 "TOOLS_AUDIT_JSONL": "1", "TOOLS_CANARY_PERCENT": "100", "TOOLS_CANARY_CALLS": ""}.items():
        monkeypatch.setenv(k, v)
    env.app.state.ctx.users.add_user("bea", PW, "admin")
    author = env.session("bea")
    author.post("/api/tools", json={"name": "lookup_crm", "title": "CRM", "connector": "crm"}, headers=author.h)
    move(env, "approve", "canary", "activate")
    return w


def ask(tmp_path, *responses, **kw):
    h = lost_card_harness(tmp_path / "h", start=listed, flows_root=connector_flows(tmp_path / "h"),
                          responses=[call("who", "lookup_crm", cid="C1001"), *responses], **kw)
    h.run("who")
    return h


def test_raw_schema_tool_receives_run_context_and_the_model_gets_only_declared_masked_fields(tmp_path, monkeypatch):
    w = setup(tmp_path / "a", monkeypatch)
    h = ask(tmp_path, say("x", "You are gold."))
    out = h.tool_outputs()[0]
    assert "s3cr3t" not in out and "secret" not in out and "4111 1111 1111 1111" not in out
    assert '"tier":"gold"' in out and '"visits":7' in out and w.hits == ["/customers/C1001"]
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_ok"


def test_the_typed_schema_has_the_owner_description_and_the_input_json_schema(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    rt = connector_tools.from_env(client=OPEN)
    (tool,) = rt.tools("c1")
    schema = tool.info.raw_schema
    assert schema["description"] == "Look up a customer's tier." and schema["parameters"]["properties"]["cid"]["pattern"] == "C[0-9]{4}"
    assert schema["parameters"]["additionalProperties"] is False and schema["parameters"]["required"] == ["cid"]


def test_a_503_then_200_is_ok_with_two_fetches_and_one_cap_spent(tmp_path, monkeypatch):
    w = setup(tmp_path / "a", monkeypatch, ("503 Service Unavailable", ""), ("200 OK", OK))
    h = ask(tmp_path, say("x", "gold"))
    assert '"tier":"gold"' in h.tool_outputs()[0] and len(w.hits) == 2
    assert h.app.state.calls[h.call_id]["connector_calls"] == 1


def test_a_404_is_one_fetch_then_tool_unavailable_is_said_and_the_turn_stops(tmp_path, monkeypatch):
    w = setup(tmp_path / "a", monkeypatch, ("404 Not Found", "{}"))
    h = ask(tmp_path)
    assert len(w.hits) == 1 and [s.text for s in h.says][-1] == lines.TOOL_UNAVAILABLE
    assert h.assistant_texts()[-1] == lines.TOOL_UNAVAILABLE
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_failed"


@pytest.mark.parametrize("body", ["not json", json.dumps({"customer": {"tier": 3, "name": "x", "visits": 1}}),
                                  json.dumps({"customer": {"tier": "gold\x1b[2J", "name": "x", "visits": 1}}),
                                  json.dumps({"customer": {"tier": "g" * 501, "name": "x", "visits": 1}}),
                                  json.dumps({"customer": {"tier": {"card": 4111111111111111}, "name": "x", "visits": 1}}),
                                  json.dumps({"customer": {"tier": "gold", "name": ["4111"], "visits": 1}})])
def test_a_bad_shape_body_is_tool_unavailable_audited_bad_shape(tmp_path, monkeypatch, body):
    setup(tmp_path / "a", monkeypatch, ("200 OK", body))
    h = ask(tmp_path)
    assert [s.text for s in h.says][-1] == lines.TOOL_UNAVAILABLE
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_bad_shape"


def test_a_wrong_type_in_args_is_bad_params_and_nothing_is_fetched(tmp_path, monkeypatch):
    w = setup(tmp_path, monkeypatch)
    rt = connector_tools.from_env(client=OPEN)
    for bad in ({"cid": 1001}, {"cid": "C1001", "x": "y"}, {}, {"cid": "../x"}):
        assert run(rt.call("lookup_crm", "c1", bad)) == "Those details were not valid for this tool."
    assert w.hits == [] and {r["reason"] for r in audit_rows(tmp_path)} == {"tool_bad_params"}


def test_the_chat_channel_says_the_chat_wording(tmp_path, monkeypatch):
    setup(tmp_path / "a", monkeypatch, ("404 Not Found", "{}"))
    h = harness(tmp_path / "h", verified=True, channel="chat", start=listed, active="lost_card",
                flows_root=connector_flows(tmp_path / "h"), responses=[call("who", "lookup_crm", cid="C1001")])
    h.run("who")
    assert [s.text for s in h.says][-1] == lines.CHAT.TOOL_UNAVAILABLE


@pytest.mark.parametrize("why,reason", [("call cap reached", "tool_cap"), ("tier too low", "tool_tier"), ("not in step", "tool_not_in_step"),
                                        ("anything else", "tool_denied")])
def test_a_gate_refusal_is_a_fixed_refusal_text_and_no_fetch(tmp_path, monkeypatch, why, reason):
    w = setup(tmp_path, monkeypatch)

    class Refuse:
        async def connector_call(self, tool, need, req):
            return {"refused": why}
    out = run(connector_tools.from_env(client=Refuse()).call("lookup_crm", "c1", {"cid": "C1001"}))
    assert out.startswith("Refused: ") and out.endswith(". Do not retry; explain to the caller.") and w.hits == []
    assert audit_rows(tmp_path)[-1]["reason"] == reason


def test_a_gate_outage_is_unavailable_not_a_denial(tmp_path, monkeypatch):
    w = setup(tmp_path, monkeypatch)

    class Down:
        async def connector_call(self, tool, need, req):
            raise OSError("down")

        async def connector_result(self, tool, outcome, req):
            pass
    for client in (Down(), None):
        assert run(connector_tools.from_env(client=client).call("lookup_crm", "c1", {"cid": "C1001"})) == lines.TOOL_UNAVAILABLE
    assert w.hits == [] and [r["reason"] for r in audit_rows(tmp_path)] == ["tool_gate_unavailable"] * 2
    assert {r["outcome"] for r in audit_rows(tmp_path)} == {"error"}


def test_a_proxy_closing_mid_handshake_is_audited_and_unavailable(tmp_path, monkeypatch):
    w = setup(tmp_path, monkeypatch)

    async def rude(r, wr):
        await r.readuntil(b"\r\n\r\n")
        wr.write(b"HTTP/1.1")
        await wr.drain()
        wr.close()
    srv = asyncio.run_coroutine_threadsafe(asyncio.start_server(rude, "127.0.0.1", 0), w.loop).result(5)
    monkeypatch.setenv("TOOLS_EGRESS_PROXY", f"127.0.0.1:{srv.sockets[0].getsockname()[1]}")
    assert run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {"cid": "C1001"})) == lines.TOOL_UNAVAILABLE
    assert [(r["outcome"], r["reason"]) for r in audit_rows(tmp_path)] == [("error", "tool_unavailable")]


def test_one_audit_row_and_one_span_per_logical_call_with_kind_reason_attempts(tmp_path, monkeypatch):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    x = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(x))
    monkeypatch.setattr(trace, "get_tracer", lambda *a, **k: p.get_tracer("t"))
    setup(tmp_path, monkeypatch, ("503 Service Unavailable", ""), ("200 OK", OK))
    run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {"cid": "C1001"}))
    (g,) = [dict(s.attributes) for s in x.get_finished_spans() if s.name == "tool.call"]
    assert {k: g[k] for k in ("synapse.tool.name", "synapse.tool.kind", "synapse.tool.outcome", "synapse.tool.reason", "synapse.tool.attempts")} == {
        "synapse.tool.name": "lookup_crm", "synapse.tool.kind": "connector", "synapse.tool.outcome": "ok", "synapse.tool.reason": "tool_ok",
        "synapse.tool.attempts": 2}
    assert len(audit_rows(tmp_path)) == 1 and "gold" not in repr(g)


@pytest.mark.slow
@pytest.mark.parametrize("typed", [True, False])
def test_a_slow_connector_call_gets_the_filler_line_with_or_without_a_declared_result(tmp_path, monkeypatch, typed):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "1.0")
    monkeypatch.delenv("SPEECH_FILLER_VARIANTS", raising=False)
    w = setup(tmp_path / "a", monkeypatch, timeout=5, **({} if typed else {"params": {"cid": {"pattern": "C[0-9]{4}", "description": "The customer id."}}, "result": {}}))
    w.delay = 1.6
    h = ask(tmp_path, say("x", "gold"), audio=0.3)
    assert h.assistant_texts().count(h.first_filler()) == 1 and "gold" in h.tool_outputs()[0]


def test_a_fast_connector_call_speaks_no_filler(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "1.0")
    setup(tmp_path / "a", monkeypatch)
    h = ask(tmp_path, say("x", "gold"), audio=0.3)
    assert h.first_filler() not in h.assistant_texts()


@pytest.mark.slow
def test_the_filler_comes_before_tool_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "1.0")
    monkeypatch.delenv("SPEECH_FILLER_VARIANTS", raising=False)
    w = setup(tmp_path / "a", monkeypatch, ("404 Not Found", "{}"), timeout=5)
    w.delay = 1.6
    h = ask(tmp_path, audio=0.3)
    heard = h.tts.requests
    assert heard.index(h.first_filler()) < heard.index(lines.TOOL_UNAVAILABLE.split(". ")[0] + ".")



def call_and_report(rt, args=None, call_id="c1"):
    async def go():
        out = await rt.call("lookup_crm", call_id, args or {"cid": "C1001"})
        await asyncio.gather(*rt.reports)
        return out
    return asyncio.run(go())


@pytest.mark.parametrize("replies,outcome", [((("200 OK", OK),), "ok"), ((("404 Not Found", "{}"),), "ok"),
                                             ((("200 OK", "not json"),), "ok"),
                                             ((("503 Service Unavailable", ""), ("502 Bad Gateway", "")), "unavailable")])
def test_one_report_per_allowed_call_and_only_a_transient_fault_is_unavailable(tmp_path, monkeypatch, replies, outcome):
    from test_connector_tools import _Open
    setup(tmp_path, monkeypatch, *replies)
    client = _Open()
    call_and_report(connector_tools.from_env(client=client))
    assert client.results == [("lookup_crm", outcome)]


class Gate:
    def __init__(self, answer):
        self.answer, self.results, self.asked = answer, [], []

    async def connector_call(self, tool, need, req):
        self.asked.append(req)
        if self.answer is None:
            raise httpx.ReadTimeout("no answer")
        return self.answer

    async def connector_result(self, tool, outcome, req):
        self.results.append((outcome, req))


def test_no_report_for_a_refusal_or_bad_params(tmp_path, monkeypatch):
    w = setup(tmp_path, monkeypatch)
    for g in (Gate({"refused": "call cap reached"}), Gate({"ok": True})):
        call_and_report(connector_tools.from_env(client=g), {"cid": 1} if g.answer == {"ok": True} else None)
        assert g.results == []
    assert w.hits == []


def test_a_gate_whose_answer_is_lost_releases_its_grant_by_request_id(tmp_path, monkeypatch):
    w = setup(tmp_path, monkeypatch)
    g = Gate(None)
    assert call_and_report(connector_tools.from_env(client=g)) == lines.TOOL_UNAVAILABLE
    assert g.results == [("cancelled", g.asked[0])] and len(g.asked[0]) == 32 and w.hits == []


def test_each_logical_call_has_its_own_request_id(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, ("200 OK", OK), ("200 OK", OK))
    g = Gate({"ok": True})
    rt = connector_tools.from_env(client=g)
    call_and_report(rt)
    call_and_report(rt)
    assert [r for _, r in g.results] == g.asked and len(set(g.asked)) == 2


def test_an_open_breaker_is_tool_breaker_open_and_tool_unavailable_with_no_fetch(tmp_path, monkeypatch):
    w = setup(tmp_path / "a", monkeypatch, ("503 Service Unavailable", ""))
    h = lost_card_harness(tmp_path / "h", start=listed, flows_root=connector_flows(tmp_path / "h"),
                          responses=[call(f"who{i}", "lookup_crm", cid=f"C100{i + 1}") for i in range(5)])  # distinct args: the same call four times in a row is a loop stop
    b = h.app.state.breaker
    b.allow("connector:crm", "other")
    b.record("connector:crm", "other", False)
    for i in range(4):
        h.run(f"who{i}")
        h.runner.run(asyncio.sleep(0.2))
    assert len(w.hits) == 8 and b.state("connector:crm") == "open"
    h.run("who4")
    assert len(w.hits) == 8 and [s.text for s in h.says][-1].startswith(lines.TOOL_UNAVAILABLE)
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_breaker_open"


def test_a_failed_report_is_logged_and_swallowed(caplog):
    import httpx
    from synapse.workers.common import CallStateClient

    def boom(request):
        raise httpx.ConnectError("down")
    c = CallStateClient("c1", "tok", agent="lost_card", base_url="http://callstate", transport=httpx.MockTransport(boom))
    c.guard_unsent = True
    with caplog.at_level("WARNING"):
        assert asyncio.run(c.connector_result("lookup_crm", "ok", "0" * 32)) is None
    assert "connector_result_failed" in caplog.text and "ConnectError" in caplog.text



def test_tool_unavailable_offers_a_person_where_the_agent_can_hand_over(tmp_path, monkeypatch):
    from test_connector_tools import granted
    from test_connector_tools import _lost_step
    setup(tmp_path / "a", monkeypatch, ("404 Not Found", "{}"))
    h = lost_card_harness(tmp_path / "h", start=lambda **k: granted(step=_lost_step("lookup_crm"), **{**k, "humans": True}),
                          flows_root=connector_flows(tmp_path / "h"), responses=[call("who", "lookup_crm", cid="C1001")])
    h.run("who")
    assert [s.text for s in h.says][-1] == f"{lines.TOOL_UNAVAILABLE} {lines.HUMAN_OFFER}"
    assert "request_human" in h.llm.tools[-1]


def _audit_fails(monkeypatch, when=lambda reason: True):
    from synapse.console.audit import JsonlAudit
    real = JsonlAudit.write

    def write(self, *a, **kw):
        if when(kw.get("reason")):
            raise OSError("no space left")
        return real(self, *a, **kw)
    monkeypatch.setattr(JsonlAudit, "write", write)


def test_an_audit_that_fails_after_a_good_fetch_says_the_fixed_line_and_offers_a_person_with_no_data(tmp_path, monkeypatch):
    from test_connector_tools import granted
    from test_connector_tools import _lost_step
    w = setup(tmp_path / "a", monkeypatch)
    _audit_fails(monkeypatch, lambda reason: reason == "tool_ok")
    h = lost_card_harness(tmp_path / "h", start=lambda **k: granted(step=_lost_step("lookup_crm"), **{**k, "humans": True}),
                          flows_root=connector_flows(tmp_path / "h"), responses=[call("who", "lookup_crm", cid="C1001")])
    h.run("who")
    assert w.hits == ["/customers/C1001"] and [s.text for s in h.says][-1] == f"{lines.TOOL_UNAVAILABLE} {lines.HUMAN_OFFER}"
    assert not any("gold" in o for o in h.tool_outputs()) and not any("gold" in t for t in h.assistant_texts())


def test_an_unreadable_export_whose_audit_fails_is_the_fixed_line_not_a_raw_error(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    rt = connector_tools.from_env(client=OPEN)
    (tmp_path / "tools-export.json").write_text("{")
    _audit_fails(monkeypatch)
    assert run(rt.call("lookup_crm", "c1", {"cid": "C1001"})) == lines.TOOL_UNAVAILABLE


def test_one_tool_with_a_bad_name_is_skipped_alone_and_audited_by_name(tmp_path, monkeypatch):
    from synapse.tools.spec import connector_spec
    setup(tmp_path, monkeypatch)
    export = tmp_path / "tools-export.json"
    d = json.loads(export.read_text())
    d["tools"].insert(0, {**d["tools"][0], "name": "bd11_lookup_1"})
    export.write_text(json.dumps(d))
    rt = connector_tools.from_env(client=OPEN)
    with pytest.raises(Exception):
        connector_spec("bd11_lookup_1", rt.connectors["crm"])
    assert [t.id for t in connector_tools.offered(rt, "c1")] == ["lookup_crm"]
    bad = [r for r in audit_rows(tmp_path) if r["reason"] == "tool_config_invalid"]
    assert [(r["outcome"], r["resource"]) for r in bad] == [("refused", "tool:bd11_lookup_1")]


def test_without_a_way_to_a_person_the_line_promises_none(tmp_path, monkeypatch):
    setup(tmp_path / "a", monkeypatch, ("404 Not Found", "{}"))
    h = ask(tmp_path)
    assert [s.text for s in h.says][-1] == lines.TOOL_UNAVAILABLE


def test_a_cancelled_call_still_reports_its_grant_and_the_cancel_propagates(tmp_path, monkeypatch):
    from test_connector_tools import _Open
    w = setup(tmp_path, monkeypatch, timeout=5)
    w.delay = 3
    client = _Open()
    rt = connector_tools.from_env(client=client)

    async def go():
        t = asyncio.ensure_future(rt.call("lookup_crm", "c1", {"cid": "C1001"}))
        await asyncio.sleep(0.5)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.gather(*rt.reports)
    asyncio.run(go())
    assert client.results == [("lookup_crm", "cancelled")]


def test_a_call_cancelled_while_the_gate_is_asked_reports_cancelled(tmp_path, monkeypatch):
    from test_connector_tools import _Open
    w = setup(tmp_path, monkeypatch)

    class Slow(_Open):
        async def connector_call(self, tool, need, req):
            await asyncio.Event().wait()
    client = Slow()
    rt = connector_tools.from_env(client=client)

    async def go():
        t = asyncio.ensure_future(rt.call("lookup_crm", "c1", {"cid": "C1001"}))
        await asyncio.sleep(0.2)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.gather(*rt.reports)
    asyncio.run(go())
    assert client.results == [("lookup_crm", "cancelled")] and w.hits == []


@pytest.mark.parametrize("body,reason", [("Gold tier.\n", "tool_ok"), ("gold\x1b[2J", "tool_bad_shape"), ("g" * 501, "tool_bad_shape")])
def test_a_typed_tool_with_no_declared_result_gets_the_same_text_limits(tmp_path, monkeypatch, body, reason):
    setup(tmp_path, monkeypatch, ("200 OK", body), result={})
    out = run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {"cid": "C1001"}))
    assert audit_rows(tmp_path)[-1]["reason"] == reason and ("Gold tier." in out) == (reason == "tool_ok")


def _blank_description(tmp_path):
    """The owner edits the file after the tool went live: the connector no longer passes the tool checklist."""
    f = tmp_path / "connectors.json"
    d = json.loads(f.read_text())
    d["connectors"][0]["description"] = ""
    f.write_text(json.dumps(d))


def test_a_live_tool_whose_connector_fails_the_checklist_is_not_offered_and_is_audited(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    _blank_description(tmp_path)
    rt = connector_tools.from_env(client=OPEN)
    assert connector_tools.offered(rt, "c1") == []
    bad = [r for r in audit_rows(tmp_path) if r["reason"] == "tool_config_invalid"]
    assert [(r["outcome"], r["resource"]) for r in bad] == [("refused", "tool:lookup_crm")]


def test_a_call_to_a_tool_whose_connector_fails_the_checklist_fetches_nothing(tmp_path, monkeypatch):
    w = setup(tmp_path, monkeypatch)
    _blank_description(tmp_path)
    out = run(connector_tools.from_env(client=OPEN).call("lookup_crm", "c1", {"cid": "C1001"}))
    assert out == "That tool is not available." and w.hits == []
    assert [r["reason"] for r in audit_rows(tmp_path)][-2:] == ["tool_config_invalid", "tool_inactive"]


@pytest.mark.parametrize("body", [{"customer": {"tier": "gold", "name": "Bea", "visits": 4111111111111111}},
                                  {"customer": {"tier": "gold", "name": "Bea", "visits": 4111111111111111.0}}])
def test_a_customer_data_number_field_is_masked_before_the_model(tmp_path, monkeypatch, body):
    setup(tmp_path, monkeypatch, ("200 OK", json.dumps(body)), path="/customers/{customer}/{cid}", data_class="personal", min_tier="strong_verified",
          result={"tier": {"path": "customer.tier", "type": "string"}, "visits": {"path": "customer.visits", "type": "number"}})
    out = call_and_report(connector_tools.from_env(client=OPEN))
    assert '"tier":"gold"' in out and "[number withheld]" in out and "4111" not in out


def test_a_public_number_field_still_reaches_the_model(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, ("200 OK", json.dumps({"customer": {"tier": "gold", "name": "Bea", "visits": 4111}})))
    assert '"visits":4111' in call_and_report(connector_tools.from_env(client=OPEN))


@pytest.mark.parametrize("body", [OK, json.dumps([{"card": 4111111111111111}]), json.dumps({"k": [1, 2]})])
def test_a_customer_data_tool_with_no_declared_result_refuses_a_json_body(tmp_path, monkeypatch, body):
    """Keys, nested objects and arrays reach the model only through declared, typed fields."""
    setup(tmp_path, monkeypatch, ("200 OK", body), result={}, path="/customers/{customer}/{cid}", data_class="personal", min_tier="strong_verified")
    out = call_and_report(connector_tools.from_env(client=OPEN))
    assert out == lines.TOOL_UNAVAILABLE and audit_rows(tmp_path)[-1]["reason"] == "tool_bad_shape"
