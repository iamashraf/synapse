"""One logging setup: every line carries the current span's trace id, or a dash."""
import ast
import io
import json
import logging
import re
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider

from synapse import logsetup
from synapse.console import __main__ as console
from scan_roots import scan

ROOT = Path(__file__).resolve().parent.parent / "synapse"


@pytest.fixture
def root_handlers():
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    root.handlers.clear()
    yield root
    root.handlers[:], root.level = saved, level


@pytest.fixture
def span():
    tracer = TracerProvider().get_tracer("t")
    with tracer.start_as_current_span("s") as s:
        yield format(s.get_span_context().trace_id, "032x")


def test_a_line_inside_a_span_carries_its_trace_id(root_handlers, span):
    buf = io.StringIO()
    logsetup.configure_logging(stream=buf)
    logging.getLogger("x").info("hello")
    assert f"trace={span} hello" in buf.getvalue()


def test_a_line_outside_a_span_says_dash(root_handlers):
    buf = io.StringIO()
    logsetup.configure_logging(stream=buf)
    logging.getLogger("x").info("hello")
    assert re.search(r"INFO x trace=- hello", buf.getvalue())


def test_configure_logging_twice_adds_one_handler(root_handlers):
    logsetup.configure_logging(stream=io.StringIO())
    logsetup.configure_logging(stream=io.StringIO())
    assert len([h for h in root_handlers.handlers if getattr(h, "_synapse", False)]) == 1


def test_console_json_line_gains_trace(span):
    log = logging.getLogger("synapse.console")
    saved = log.handlers[:]
    log.handlers.clear()
    try:
        buf = io.StringIO()
        console.configure_logging(stream=buf)
        log.info(json.dumps({"event": "e"}))
        log.info("plain")
        first, second = buf.getvalue().splitlines()
        assert json.loads(first) == {"trace": span, "event": "e"}
        assert second == "plain"
    finally:
        log.handlers[:] = saved


@pytest.mark.parametrize("msg", ['{"not json', '{"a": 1', "{}x", "[1]"])
def test_console_line_that_is_not_a_json_object_is_left_alone(span, msg):
    assert _console_lines(msg) == [msg]


def test_console_record_with_its_own_trace_key_stays_one_valid_object(span):
    [line] = _console_lines(json.dumps({"trace": "mine", "event": "e"}))
    assert json.loads(line) == {"trace": span, "event": "e"} and line.count('"trace"') == 1


def test_console_handler_uses_the_shared_trace_filter():
    log = logging.getLogger("synapse.console")
    saved = log.handlers[:]
    log.handlers.clear()
    try:
        console.configure_logging(stream=io.StringIO())
        assert logsetup.TRACE_IDS in log.handlers[0].filters
    finally:
        log.handlers[:] = saved


def _console_lines(*msgs):
    log = logging.getLogger("synapse.console")
    saved = log.handlers[:]
    log.handlers.clear()
    try:
        buf = io.StringIO()
        console.configure_logging(stream=buf)
        for m in msgs:
            log.info("%s", m)
        return buf.getvalue().splitlines()
    finally:
        log.handlers[:] = saved


def test_no_entry_point_calls_basicConfig():
    hits = []
    for f in scan(ROOT, "*.py", 400):
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "basicConfig":
                hits.append(f"{f.relative_to(ROOT)}:{n.lineno}")
    assert not hits


@pytest.mark.parametrize("devmode", [False, True])
def test_worker_lines_show_the_trace_id_in_both_livekit_formats(root_handlers, span, devmode, capsys):
    from livekit.agents.cli.log import setup_logging
    setup_logging("INFO", devmode=devmode, console=False)
    logsetup.stamp_trace_ids()
    assert all(any(isinstance(f, logsetup.TraceIds) for f in h.filters) for h in root_handlers.handlers)
    logging.getLogger("x").info("hello")
    err = capsys.readouterr()
    assert span in err.out + err.err


TID, SID, CALL = "ab" * 16, "cd" * 8, "e" * 32


@pytest.fixture
def both_stamps(root_handlers):
    """A console record runs through both stamps: the console JSON line and, propagated, the logsetup root line. Returns
    a reader of the trace each line got, checked to agree."""
    root_buf, con_buf = io.StringIO(), io.StringIO()
    logsetup.configure_logging(stream=root_buf)
    log = logging.getLogger("synapse.console")
    saved = log.handlers[:]
    log.handlers.clear()

    def read():
        roots = re.findall(r" trace=(\S+) ", root_buf.getvalue())
        cons = [json.loads(line)["trace"] for line in con_buf.getvalue().splitlines()]
        assert roots == cons
        return roots
    try:
        console.configure_logging(stream=con_buf)
        yield read
    finally:
        log.handlers[:] = saved


def _say(event):
    logging.getLogger("synapse.console").info(json.dumps({"event": event}))


def test_a_span_under_call_drops_stamps_a_dash(both_stamps):
    """Valid but unsampled (livekit's job_entrypoint with no traceparent): Langfuse never gets it, so no line names it."""
    from synapse.tracing import UNDER_CALL
    with TracerProvider(sampler=UNDER_CALL).get_tracer("t").start_as_current_span("job_entrypoint") as s:
        assert s.get_span_context().is_valid and not s.get_span_context().trace_flags.sampled
        _say("job start")
    assert both_stamps() == ["-"]


def test_a_sampled_call_span_stamps_the_call_trace(both_stamps):
    from opentelemetry.propagate import extract

    from synapse.tracing import UNDER_CALL
    tracer = TracerProvider(sampler=UNDER_CALL).get_tracer("t")
    with tracer.start_as_current_span("turn", context=extract({"traceparent": f"00-{TID}-{SID}-01"})):
        _say("in the call")
    assert both_stamps() == [TID]


def test_a_call_joined_scratch_span_stamps_the_call_trace_and_an_unknown_call_a_dash(both_stamps, mem):
    """A request for a stored call runs on an unsampled scratch span under the call's root: its lines name the call. An
    unknown call's request has a random trace nothing exports."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from synapse.tracing import trace_requests
    app = FastAPI()

    @app.get("/calls/{call_id}/state")
    def state(call_id: str):
        _say("state read")
        return {}

    trace_requests(app, "callstate", mem[0], stored_trace={CALL: (TID, SID)}.get)
    c = TestClient(app)
    assert c.get(f"/calls/{CALL}/state").status_code == 200
    assert c.get(f"/calls/{'f' * 32}/state").status_code == 200
    assert both_stamps() == [TID, "-"]


def test_logsetup_and_the_otel_log_handler_share_one_exported_predicate():
    """The stdout line and the OTLP record must agree on whether a trace is named: both call logtrace.exported_trace."""
    from synapse import logtrace, otel
    assert logsetup.exported_trace is logtrace.exported_trace is otel.exported_trace
    assert logsetup.UNEXPORTED is logtrace.UNEXPORTED is otel.UNEXPORTED
    for decide in (logsetup.TraceIds.filter, otel.MaskLogs.on_emit):  # and each actually consults it
        assert {"exported_trace", "UNEXPORTED"} <= set(decide.__code__.co_names), decide
