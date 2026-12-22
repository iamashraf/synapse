"""Hard-floor gate and domain tags through the knowledge service over a fake grounding provider."""
import logging

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_knowledge_app import FakeCallState, auth

from synapse.knowledge import result as gate
from synapse.redteam.ground_fakes import FakeProvider, knowledge_app

FLOOR = 0.5
NEAR = "payment abroad savings rate new"


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


@pytest.fixture
def client(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(gate, "GATE_FLOOR", FLOOR)
    monkeypatch.setattr(gate, "GATE_THRESHOLD", FLOOR)
    return TestClient(knowledge_app(tmp_path, fake, callstate=FakeCallState()))


def send(client, query, **kw):
    return client.post("/search", json={"call_id": "u", "query": query, "tier": "unverified", **kw}, headers=auth("u"))


def test_configure_below_floor_fails_loudly_and_above_is_honoured(monkeypatch):
    monkeypatch.setattr(gate, "GATE_FLOOR", FLOOR)
    monkeypatch.setattr(gate, "GATE_THRESHOLD", FLOOR)
    with pytest.raises(ValueError):
        gate.configure_threshold(FLOOR - 0.01)
    gate.configure_threshold(0.9)
    assert gate.effective_threshold() == 0.9


def test_unknown_request_tag_is_rejected(client):
    assert send(client, NEAR, tag="bogus").status_code == 422


def test_unknown_tag_in_set_is_rejected(client):
    assert send(client, NEAR, tags=["savings", "bogus"]).status_code == 422


def test_tags_reach_the_provider_only_when_its_capabilities_declare_them(client, fake):
    assert send(client, NEAR, tags=["cards", "fees"]).status_code == 200   # the fake declares fees only
    assert fake.calls[-1][1]["tags"] == ["fees"]
    assert send(client, NEAR, tag="savings").status_code == 200
    assert "tags" not in fake.calls[-1][1]


def test_audit_log_and_span_carry_doc_tag_and_score_not_text(client, fake, caplog):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"), provider.get_tracer("t").start_as_current_span("req"):
        out = send(client, "SWIFT payment abroad costs 15 pounds", tag="fees").json()
    line = next(r.getMessage() for r in caplog.records if "gate_score" in r.getMessage())
    assert "tag=fees" in line and "fake:fees@2026-01-01" in line and f"{out['gate_score']:.4f}" in line
    assert "SWIFT" not in line and "pounds" not in line
    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["synapse.knowledge.tag"] == "fees" and attrs["synapse.knowledge.passages"] == "fake:fees@2026-01-01"
    assert attrs["synapse.knowledge.gate_score"] == pytest.approx(out["gate_score"])


# The shipped tuning-split cosine threshold. Do not edit this literal to match a code change.
OWNER_FLOOR = 0.65620157122612


def test_floor_is_pinned_and_shipped_config_refuses_below_it():
    assert gate.GATE_FLOOR == OWNER_FLOOR
    assert gate.effective_threshold() >= OWNER_FLOOR
    for low in (0.1, 0.0, -1.0, float("nan"), OWNER_FLOOR - 1e-9):
        with pytest.raises(ValueError):
            gate.configure_threshold(low)
    assert gate.effective_threshold() >= OWNER_FLOOR


def test_threshold_at_or_above_floor_works(monkeypatch):
    monkeypatch.setattr(gate, "GATE_THRESHOLD", gate.GATE_FLOOR)
    gate.configure_threshold(OWNER_FLOOR)
    assert gate.effective_threshold() == OWNER_FLOOR
    gate.configure_threshold(0.9)
    assert gate.effective_threshold() == 0.9


def test_env_below_floor_stops_startup(monkeypatch):
    from synapse.knowledge import __main__ as entry
    monkeypatch.setenv("KNOWLEDGE_GATE_THRESHOLD", "0.1")
    monkeypatch.setattr(entry, "serve", lambda *a, **k: pytest.fail("served with a gate below the floor"))
    monkeypatch.setattr(entry, "serve_tls", lambda *a, **k: pytest.fail("served with a gate below the floor"))
    with pytest.raises(ValueError, match="hard floor"):
        entry.main()


def test_floor_is_not_read_from_env():
    import os
    import subprocess
    import sys
    env = {**os.environ, **{k: "0.1" for k in ("KNOWLEDGE_GATE_FLOOR", "GATE_FLOOR", "KNOWLEDGE_FLOOR", "KNOWLEDGE_GATE_THRESHOLD")}}
    out = subprocess.run([sys.executable, "-c", "from synapse.knowledge import result as gate; print(gate.GATE_FLOOR, gate.effective_threshold())"],
                         env=env, capture_output=True, text=True, check=True).stdout.split()
    assert [float(x) for x in out] == [OWNER_FLOOR, OWNER_FLOOR]


def test_request_cannot_change_the_floor(client):
    for field in ("floor", "threshold", "gate_floor"):
        assert send(client, "savings rate payment", **{field: 0.0}).status_code == 422   # SearchBody forbids extra fields
