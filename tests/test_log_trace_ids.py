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
    for f in ROOT.rglob("*.py"):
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
