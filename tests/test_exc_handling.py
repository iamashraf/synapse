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


def test_the_guard_masks_strictly_and_logs_when_its_cue_state_fails(caplog, monkeypatch):
    from synapse import guard
    monkeypatch.setattr(guard.cue_state, "step", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    with caplog.at_level(logging.WARNING):
        out = guard.mask_display("my pin is 1234", call_id="a" * 32)
    assert "1234" not in out and _warned(caplog) == ["guard cue state failed: RuntimeError"]
