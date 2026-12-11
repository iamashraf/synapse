"""Every reason the worker and the refusal paths write is registered; the hand copies of the end reasons match the store."""
import re
import typing
from pathlib import Path

from synapse.audit.reasons import registered
from synapse.callstate import app as cs_app, store
from synapse.console import calls_api

ROOT = Path(__file__).resolve().parents[1] / "synapse"


def test_worker_refusal_reasons_are_registered():
    assert all(registered(reason) for _, _, reason in cs_app.WORKER_REFUSALS.values())


def test_every_audit_row_reason_literal_in_the_worker_loop_is_registered():
    rows = re.findall(r'\("[\w.]+", "\w+", "([^"]+)"\)', (ROOT / "workers" / "base.py").read_text())
    assert {"turn_wall", "tool call limit"} <= set(rows)
    assert [r for r in rows if not registered(r)] == []


def test_end_reasons_match_the_console_pattern_and_are_registered():
    pattern = next(m.pattern for m in typing.get_args(calls_api.Reason) if hasattr(m, "pattern"))
    assert set(store.END_REASONS) == set(pattern.split("|"))
    assert all(registered(r) for r in store.END_REASONS)
