"""Exception handling: a handler catches what it expects and says so; a failure that must not stop the work is logged
(the class only), never swallowed unseen; a bug outside the expected set is not mistaken for damaged data."""
import json
import logging

import pytest

from synapse import errlog


@pytest.fixture(autouse=True)
def _fresh_limiter(monkeypatch):
    monkeypatch.setattr(errlog, "_last", {})


def _warned(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "synapse.errlog"]


# ---- audit: damaged data is reported as such; a bug is not


def test_a_head_with_the_wrong_types_is_malformed_even_under_python_O(tmp_path):
    from synapse.audit import verify
    (tmp_path / verify.HEAD).write_text(json.dumps({"seq": "7", "mac": "m"}))
    assert verify.read_head(tmp_path) == {"seq": -1, "mac": ""}


def test_a_bug_while_reading_the_head_is_not_called_malformed(tmp_path, monkeypatch):
    from synapse.audit import verify
    (tmp_path / verify.HEAD).write_text(json.dumps({"seq": 1, "mac": "m"}))
    monkeypatch.setattr(verify.json, "loads", lambda _: (_ for _ in ()).throw(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        verify.read_head(tmp_path)


def test_last_row_of_a_damaged_segment_is_none_and_a_bug_propagates(tmp_path, monkeypatch):
    from synapse.audit import chain
    seg = tmp_path / "s.jsonl"
    seg.write_bytes(b"not json\n")
    assert chain._last_row(seg) is None
    seg.write_bytes(b"")
    assert chain._last_row(seg) is None
    monkeypatch.setattr(chain.json, "loads", lambda _: (_ for _ in ()).throw(RuntimeError("bug")))
    seg.write_bytes(b"{}\n")
    with pytest.raises(RuntimeError):
        chain._last_row(seg)


# ---- transactions: a rollback SQLite already did never replaces the real error


def test_a_console_tx_raises_the_real_error_after_sqlite_rolled_back(tmp_path):
    from synapse.console import store
    with pytest.raises(ValueError):
        with store.tx(tmp_path / "c.db") as c:
            c.execute("ROLLBACK")  # as SQLite does itself on some errors
            raise ValueError("the real error")


def test_a_callstate_immediate_tx_raises_the_real_error_after_sqlite_rolled_back(tmp_path):
    import sqlite3
    from synapse.callstate.app import _immediate
    db = sqlite3.connect(tmp_path / "b.db", isolation_level=None)
    with pytest.raises(ValueError):
        with _immediate(db):
            db.execute("ROLLBACK")
            raise ValueError("the real error")


# ---- otel and tracing: never fail the work, never silent


def test_an_otel_metric_failure_is_logged_once_by_class(caplog, monkeypatch):
    from synapse import otel

    class Broken:
        def record(self, *a, **k):
            raise ValueError("4111111111111111")

    class T:
        token_usage = operation_duration = Broken()
    monkeypatch.setattr(otel, "_current", T())
    with caplog.at_level(logging.WARNING):
        otel.genai("claude-x", 1, 2, 0.1)
        otel.genai("claude-x", 1, 2, 0.1)
    assert _warned(caplog) == ["otel genai metric failed: ValueError"]
    assert "4111" not in caplog.text


def test_a_moment_span_failure_is_logged(caplog, monkeypatch):
    from synapse import tracing
    monkeypatch.setattr(tracing, "_span_value_ok", lambda k, v: (_ for _ in ()).throw(TypeError("x")))
    with caplog.at_level(logging.WARNING):
        tracing.emit_span("guard.verdict", {"synapse.guard.verdict": "ok"})
    assert _warned(caplog) == ["trace moment span failed: TypeError"]


def test_an_unreadable_history_is_withheld_and_logged(caplog):
    from synapse import tracing
    with caplog.at_level(logging.WARNING):
        assert tracing._history_without_results("{not json") == tracing.WITHHELD
    assert _warned(caplog) == ["trace history parse failed: JSONDecodeError"]


# ---- console, tls: a background loop survives one bad round and says so


def test_the_event_feed_keeps_polling_after_a_crashed_round(caplog, monkeypatch):
    import asyncio
    from synapse.console import events
    hub = events.EventHub(object(), None, poll_interval=0.0, backoff_cap=0.0)
    rounds = []

    async def poll_once():
        rounds.append(1)
        if len(rounds) == 1:
            raise KeyError("item")
    monkeypatch.setattr(hub, "poll_once", poll_once)

    async def run():
        hub.start()
        while len(rounds) < 3:
            await asyncio.sleep(0)
        await hub.stop()
    with caplog.at_level(logging.ERROR):
        asyncio.run(asyncio.wait_for(run(), 5))  # a feed that died on the first round never gets there
    assert len(rounds) >= 3 and '"error_type": "KeyError"' in caplog.text


def test_tls_reload_keeps_running_after_a_failed_round(caplog):
    import asyncio
    from types import SimpleNamespace
    from synapse.tls import asgi
    calls = []

    def reload():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("gone")
        if len(calls) == 3:
            raise asyncio.CancelledError
    t = SimpleNamespace(listener=SimpleNamespace(name="api"), reload=reload)
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        asyncio.run(asgi.ServerTls.reload_forever(t, 0))
    assert len(calls) == 3 and "tls reload failed for api: OSError" in caplog.text


def test_the_tools_export_timer_survives_a_failed_write(caplog):
    import asyncio
    from types import SimpleNamespace
    from synapse.console.app import _export_timer
    calls = []

    def publish():
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("bad row")
        if len(calls) == 2:
            raise asyncio.CancelledError
    app = SimpleNamespace(state=SimpleNamespace(tools_every=0, tools_publish=publish))
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(_export_timer(app), 5))
    assert len(calls) == 2 and _warned(caplog) == ["tools export timer failed: ValueError"]


# ---- narrowed parsers: the expected bad input still falls back; a bug is not hidden


def test_provider_error_facts_read_bad_bodies_and_no_request():
    import httpx
    from synapse.providers.factory import _error_facts
    assert _error_facts(httpx.Response(500, content=b"not json")) == {}
    assert _error_facts(httpx.Response(500, json=["a list"])) == {}
    req = httpx.Request("POST", "http://x", json={"model": "claude-x-1"})
    assert _error_facts(httpx.Response(500, json={"error": {"type": "overloaded_error"}}, request=req))["type"]


def test_gepa_version_is_none_only_when_not_installed(monkeypatch):
    import importlib.metadata as md
    from synapse.loop.proposer import GepaProposer
    p = object.__new__(GepaProposer)
    monkeypatch.setattr(md, "version", lambda n: (_ for _ in ()).throw(md.PackageNotFoundError(n)))
    assert p.version is None
    monkeypatch.setattr(md, "version", lambda n: (_ for _ in ()).throw(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        p.version


def test_a_ctrl_c_during_a_seed_write_rolls_back_and_stays_a_ctrl_c(tmp_path, monkeypatch):
    from synapse import seedfile
    p = tmp_path / "seed"
    seedfile.write_text_0600(p, "old\n")
    monkeypatch.setattr(seedfile, "_write_all", lambda fd, data: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        seedfile.write_text_0600(p, "new\n")
    monkeypatch.undo()
    assert seedfile.read_text(p) == "old\n"


def test_a_ctrl_c_during_an_in_place_write_stays_a_ctrl_c(monkeypatch):
    from synapse import seedfile
    import os
    r, w = os.pipe()
    writes = []

    def write_all(fd, data):  # the new bytes fail; the rollback's old bytes go through
        writes.append(data)
        if data == b"new":
            raise first
    monkeypatch.setattr(seedfile.os, "ftruncate", lambda *a: None)
    monkeypatch.setattr(seedfile.os, "lseek", lambda *a: 0)
    monkeypatch.setattr(seedfile, "_write_all", write_all)
    try:
        first = KeyboardInterrupt()
        with pytest.raises(KeyboardInterrupt):
            seedfile._in_place(w, b"new", b"old")
        first = OSError(28, "full")
        with pytest.raises(seedfile.SeedFileError):
            seedfile._in_place(w, b"new", b"old")
        assert writes == [b"new", b"old", b"new", b"old"]
    finally:
        os.close(r)
        os.close(w)


def test_a_dispatch_retry_is_logged_by_class(caplog):
    from synapse.callstate.app import dispatch_with_retry

    class D:
        n = 0

        def dispatch(self, *a):
            self.n += 1
            if self.n == 1:
                raise ConnectionError("http://secret-host/")
            return "ok"
    with caplog.at_level(logging.WARNING):
        assert dispatch_with_retry(D(), "a", "room-1", "m", sleep=lambda s: None) == "ok"
    assert "room-1: dispatch try 1 failed: ConnectionError" in caplog.text and "secret-host" not in caplog.text


def test_tool_lookups_fall_back_on_a_bad_export_and_not_on_a_bug(tmp_path, monkeypatch):
    from synapse.callstate import app
    monkeypatch.delenv("TOOLS_EXPORT", raising=False)
    assert app.tool_ref("x") == "tool:*" and app.tool_connector("x") is None and app.owner_need("x") == ""
    bad = tmp_path / "export.json"
    bad.write_text("not json")
    monkeypatch.setenv("TOOLS_EXPORT", str(bad))
    assert app.tool_ref("x") == "tool:*" and app.tool_connector("x") is None and app.owner_need("x") == ""
    monkeypatch.setattr(app.json, "loads", lambda _: (_ for _ in ()).throw(RuntimeError("bug")))
    for f in (app.tool_ref, app.tool_connector, app.owner_need):
        with pytest.raises(RuntimeError):
            f("x")


def test_a_flow_part_that_cannot_be_read_is_unusable_and_logged(caplog):
    from synapse.callstate import flowstate
    fn = next(v for k, v in vars(flowstate).items() if callable(v) and getattr(v, "__doc__", "") and
              "still is what it was pinned as" in v.__doc__)
    with caplog.at_level(logging.WARNING):
        assert fn({"no": "doc"}) is False
    assert _warned(caplog) and _warned(caplog)[0].startswith("stored flow part check failed: ")


# ---- worker: never ends the call, never silent, the class only


def test_bank_down_names_the_class_it_fell_on(caplog):
    from types import SimpleNamespace
    from livekit.agents import StopResponse
    from synapse.workers.tools.account import bank_down
    said = []
    ctx = SimpleNamespace(userdata=SimpleNamespace(call_id="c1", lines=SimpleNamespace(BANK_DOWN="down")),
                          session=SimpleNamespace(say=said.append))
    with caplog.at_level(logging.WARNING), pytest.raises(StopResponse):
        bank_down(ctx, KeyError("4111"))
    assert said == ["down"] and "error=KeyError" in caplog.text and "4111" not in caplog.text


def test_a_failed_post_to_call_state_is_logged_and_never_raises(caplog):
    import asyncio
    from synapse.workers.common import CallStateClient

    class Down:
        async def post(self, *a, **k):
            raise ConnectionError("http://callstate/secret")
    c = object.__new__(CallStateClient)
    c._http, c.call_id, c._sid = Down(), "c1", lambda: {}
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(c.speaking("caller", True)) is False
        assert asyncio.run(c.flow_hold("x")) is False
    assert _warned(caplog) == ["call-state speaking failed: ConnectionError", "call-state flow hold failed: ConnectionError"]
    assert "secret" not in caplog.text


def test_a_dependency_probe_failure_says_which_class(caplog):
    from synapse.workers.faults import DependencyHealth
    h = DependencyHealth({"stt": lambda: (_ for _ in ()).throw(TimeoutError())}, failures=2)
    with caplog.at_level(logging.WARNING):
        h.probe_once()
    assert _warned(caplog) == ["dependency probe stt failed: TimeoutError"] and h.healthy


def test_a_masking_fault_in_the_log_filter_withholds_and_says_so(caplog, monkeypatch):
    from synapse.workers import common
    monkeypatch.setattr(common, "_mask_value", lambda v: (_ for _ in ()).throw(TypeError()))
    rec = logging.LogRecord("x", logging.INFO, "f", 1, "m", None, None)
    rec.__dict__["lk.pii.text"] = "4111 1111"
    with caplog.at_level(logging.WARNING):
        assert common._PII_FILTER.filter(rec) is True
    assert rec.__dict__["lk.pii.text"] == "[withheld]" and _warned(caplog) == ["log pii mask failed: TypeError"]


def test_not_joined_reads_only_the_409_body():
    import httpx
    from synapse.workers.verify import _not_joined
    e = httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://x"), response=httpx.Response(409, content=b"<html>"))
    assert _not_joined(e) is False
    e = httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://x"), response=httpx.Response(409, json={"detail": "caller not joined"}))
    assert _not_joined(e) is True


def test_a_failing_role_directory_denies_and_says_so(caplog):
    from synapse.studio.assistant.tools import current_role
    with caplog.at_level(logging.WARNING):
        assert current_role(lambda u: (_ for _ in ()).throw(OSError("ldap://x")), "ann") is None
    assert _warned(caplog) == ["assistant role directory failed: OSError"]


def test_a_background_task_failure_is_logged_and_a_cancel_is_not(caplog):
    import asyncio

    async def run():
        async def boom():
            raise KeyError("4111")
        bad = asyncio.create_task(boom())
        bad.add_done_callback(errlog.task_failed("keypad watch"))
        quiet = asyncio.create_task(asyncio.sleep(10))
        quiet.add_done_callback(errlog.task_failed("quiet"))
        quiet.cancel()
        await asyncio.gather(bad, quiet, return_exceptions=True)
        await asyncio.sleep(0)
    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
    assert _warned(caplog) == ["keypad watch failed: KeyError"] and "4111" not in caplog.text


def test_a_score_whose_body_will_not_build_is_one_lost_score(caplog, monkeypatch):
    import asyncio
    from synapse.callstate import scores
    monkeypatch.setattr(scores, "langfuse_body", lambda s: (_ for _ in ()).throw(TypeError()))
    sink = object.__new__(scores.LangfuseScoreSink)
    sink.http = type("H", (), {"post": lambda *a, **k: None})()
    s = type("S", (), {"name": "n", "call_id": "c"})()
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(sink._send(s)) is False
    assert "score post failed: TypeError" in caplog.text


def test_the_guard_masks_strictly_and_logs_when_its_cue_state_fails(caplog, monkeypatch):
    from synapse import guard
    monkeypatch.setattr(guard.cue_state, "step", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    with caplog.at_level(logging.WARNING):
        out = guard.mask_display("my pin is 1234", call_id="a" * 32)
    assert "1234" not in out and _warned(caplog) == ["guard cue state failed: RuntimeError"]


def test_a_session_that_did_not_start_is_logged_by_class_only(caplog, monkeypatch):
    import asyncio

    from session_harness import fake_job_ctx
    from synapse.workers import agent
    monkeypatch.delenv("ESCALATION_HUMANS", raising=False)
    ctx = fake_job_ctx(monkeypatch)
    built = agent.build_session

    def build(vad, deps):
        s = built(vad, deps)

        async def start(**kw):
            raise RuntimeError("caller 4111 1111 1111 1111, Bearer sk-SYNTHETIC")
        s.start = start
        return s
    monkeypatch.setattr(agent, "build_session", build)
    with caplog.at_level(logging.ERROR, logger="synapse.workers.agent"):
        asyncio.run(agent.entrypoint(ctx))
    rows = [r for r in caplog.records if r.name == "synapse.workers.agent"]
    assert [r.getMessage() for r in rows] == ["call c1: the session did not start: RuntimeError"]
    assert all(r.exc_info is None for r in rows)  # a traceback would carry the message text
