"""The console's own logger is configured at startup: INFO JSON lines on stderr, ids only (caplog does none of it here)."""
import io
import json
import logging

import pytest

from console_fixtures import CALL, calls_env
from synapse.console import __main__ as cli
from test_console_events import poll


@pytest.fixture
def clean_logger():
    log = logging.getLogger("synapse.console")
    saved = (log.handlers[:], log.level, log.propagate)
    log.handlers.clear()
    yield log
    log.handlers[:], log.level, log.propagate = saved[0], saved[1], saved[2]


def test_configure_logging_makes_hub_emit_visible_as_one_json_line(tmp_path, clean_logger):
    buf = io.StringIO()
    cli.configure_logging(stream=buf)
    cli.configure_logging(stream=buf)  # twice: still one handler, no doubled lines
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.say(CALL, "caller", "my pin is 4821 and so on")
    poll(env)
    clean_logger.debug("a debug line that must not appear")
    lines = [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]
    emits = [x for x in lines if x.get("event") == "hub_emit" and x["call_id"] == CALL]
    assert emits and all(set(x) == {"event", "kind", "call_id", "event_id"} for x in emits)
    assert len(emits) == len({x["event_id"] for x in emits})
    assert "debug line" not in buf.getvalue() and "4821" not in buf.getvalue()


def test_serve_configures_logging_before_it_starts(tmp_path, monkeypatch):
    order = []
    monkeypatch.setenv("CONSOLE_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setattr(cli, "configure_logging", lambda *a, **k: order.append("logging"))
    monkeypatch.setattr(cli.serving, "serve", lambda *a, **k: order.append("serve"))
    cli.run_serve()
    assert order == ["logging", "serve"]
