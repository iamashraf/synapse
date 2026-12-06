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
