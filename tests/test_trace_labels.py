"""Langfuse's release, environment, tags and trace name: on every exported span of a harnessed call, labels only, and a value of
the wrong shape (a card number, a name, free text) never leaves as written. The masking itself is tests/test_trace_masking.py."""
import re

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse import tracing
from synapse.callstate.app import create_app
from synapse.tracing import (ENVIRONMENT_KEY, RELEASE_KEY, TAGS_KEY, TRACE_NAME_KEY, WITHHELD, CallSpanProcessor, MaskingExporter,
                             call_tags, emit_span, trace_labels)
from fake_llm import say
from session_harness import FakeDispatcher, harness, main_line_flows
from seeded import snapshot as seeded_snapshot
from tests.test_callstate_staff_wiring import ORIGIN

LABELS = {"SYNAPSE_RELEASE": "f088814d1a2b", "SYNAPSE_TRACE_ENV": "demo"}
CARD, NAME, PHONE = "4111111111111111", "Jane Doe", "+15550100012"  # personal-looking values
NEW_KEYS = {RELEASE_KEY, ENVIRONMENT_KEY, TAGS_KEY, TRACE_NAME_KEY}


@pytest.fixture
def labelled(monkeypatch):
    for k, v in LABELS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SYNAPSE_MODEL_PROFILE", raising=False)


def masked_provider():
    mem = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(mem)))
    return provider, mem


def test_labels_come_from_the_env_and_a_wrong_shape_is_left_out():
    assert trace_labels(LABELS) == {RELEASE_KEY: "f088814d1a2b", ENVIRONMENT_KEY: "demo"}
    assert trace_labels({"SYNAPSE_RELEASE": "unknown", "SYNAPSE_TRACE_ENV": "test"}) == {RELEASE_KEY: "unknown", ENVIRONMENT_KEY: "test"}
    assert trace_labels({}) == {}  # unset: Langfuse's own default environment, no release
    for release, env in ((CARD, "prod"), (NAME, NAME), (PHONE, "langfuse"), ("f088814d\n", "Demo"), ("abc", "stack ")):
        assert trace_labels({"SYNAPSE_RELEASE": release, "SYNAPSE_TRACE_ENV": env}) == {}, (release, env)


def test_tags_are_labels_only():
    assert call_tags("lost_card", "langgraph", {"SYNAPSE_MODEL_PROFILE": "local", "TTS_MODEL": "mlx-community/Kokoro-82M-bf16"}) == {
        TAGS_KEY: ["agent:lost_card", "engine:langgraph", "models:local", "speech:mlx"]}
    assert call_tags("lost_card", "", {"TTS_MODEL": "kokoro"}) == {TAGS_KEY: ["agent:lost_card"]}  # the base speech service: no arm tag
    assert call_tags("front_door", "", {}) == {TAGS_KEY: ["agent:front_door"]}
    assert call_tags(NAME, CARD, {"SYNAPSE_MODEL_PROFILE": PHONE}) == {}
    assert call_tags("", "", {}) == {}


def test_the_exporter_withholds_a_new_key_of_the_wrong_shape():
    """Defence behind the source checks: a span that sets the keys itself still cannot export a card, a name or free text."""
    provider, mem = masked_provider()
    bad = {RELEASE_KEY: CARD, ENVIRONMENT_KEY: NAME, TRACE_NAME_KEY: "my pin is 4821", TAGS_KEY: ["agent:lost_card", f"customer:{CARD}"]}
    with provider.get_tracer("t").start_as_current_span("x", attributes=bad):
        pass
    a = mem.get_finished_spans()[0].attributes
    assert {k: a[k] for k in NEW_KEYS} == dict.fromkeys(NEW_KEYS, WITHHELD)
    good = {RELEASE_KEY: "f088814d1a2b", ENVIRONMENT_KEY: "stack", TRACE_NAME_KEY: "chat", TAGS_KEY: ["agent:lost_card"]}
    with provider.get_tracer("t").start_as_current_span("y", attributes=good):
        pass
    a = mem.get_finished_spans()[1].attributes
    assert {k: (list(v) if k == TAGS_KEY else v) for k, v in a.items() if k in NEW_KEYS} == good


SECRET = "my pin is 4821"


def test_the_new_keys_are_shape_checked_never_plain():
    """PLAIN_KEYS leave as written; SPAN_KEYS only when the value fits its shape. The new keys must be the second kind."""
    assert NEW_KEYS <= tracing.SPAN_KEYS and not NEW_KEYS & tracing.PLAIN_KEYS
    assert not [k for k in NEW_KEYS if k.startswith(tracing.PLAIN_PREFIXES)]
    assert NEW_KEYS - {TAGS_KEY} <= set(tracing._SHAPE) and not {TAGS_KEY} & tracing._NUMERIC


# a key that names a person or holds what identifies one: never on an allowlist, never exported (forget-me cannot reach Langfuse)
PERSONAL = re.compile(r"(?:^|\.)(?:user|enduser)(?:\.|$)|user[._]?id|customer|caller[._]|person|phone|email|card|birth|address", re.I)


def _allowlisted(k: str, v) -> bool:
    """Exported as written only for an allowlisted key; any other key is content, which the exporter masked."""
    if k in tracing.PLAIN_KEYS or k.startswith(tracing.PLAIN_PREFIXES) or k in tracing.SPAN_KEYS or k.startswith("synapse.turn."):
        return True
    return k in (tracing.LF_INPUT, tracing.LF_OUTPUT) or isinstance(v, int | float) or v == WITHHELD or tracing._is_content(k)


def _assert_nothing_personal(spans):
    """Every exported key is allowlisted (an id, code or count) or its value was masked, no key looks personal, and what the
    caller said never leaves."""
    for s in spans:
        for k, v in s.attributes.items():
            assert "4821" not in repr(v), (s.name, k)
            assert _allowlisted(k, v), (s.name, k)
            assert not PERSONAL.search(k), (s.name, k)
            if k in NEW_KEYS:
                assert v != WITHHELD and tracing._span_value_ok(k, v), (s.name, k, v)


def test_no_allowlist_holds_a_personal_looking_key_and_the_tripwire_fires():
    lists = tracing.PLAIN_KEYS | tracing.SPAN_KEYS | tracing.COLLECTOR_SPAN_KEYS
    assert not [k for k in lists if PERSONAL.search(k)]
    provider, mem = masked_provider()
    for bad in ({"langfuse.user.id": "C1001"}, {"user.id": "Jane"}, {"customer_id": "C1001"}, {"synapse.caller_phone": "x"}):
        with provider.get_tracer("t").start_as_current_span("x", attributes=bad):
            pass
        with pytest.raises(AssertionError):
            _assert_nothing_personal(mem.get_finished_spans()[-1:])


def test_a_harnessed_call_exports_the_labels_on_every_span(tmp_path, labelled, livekit_tracer):
    from livekit.agents.telemetry import set_tracer_provider
    provider, mem = masked_provider()  # call-state's
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), flows_root=main_line_flows(),
                     studio_snapshot=seeded_snapshot(), tracer_provider=provider)
    worker = TracerProvider()  # the worker's, into the same exporter: CallSpanProcessor stamps each span, as setup_tracing does
    seen = {}
    worker.add_span_processor(CallSpanProcessor(lambda: seen.get("call") and (seen["call"], "front_door"),
                                                lambda agent: {"synapse.flow.engine": "direct"}))
    worker.add_span_processor(SimpleSpanProcessor(MaskingExporter(mem)))
    set_tracer_provider(worker, allow_pii=True)
    h = harness(tmp_path, responses=[say(f"hi, {SECRET}", "Hello, how can I help?")], app=app)
    seen["call"] = h.call_id
    h.run(f"hi, {SECRET}")
    emit_span("handoff", {"synapse.handoff.from": "front_door", "synapse.handoff.to": "lost_card"}, h.call_id)
    h.close()

    spans = mem.get_finished_spans()
    session = [s for s in spans if s.attributes.get("langfuse.session.id") == h.call_id]
    # no span of a session lands in Langfuse's "default" environment (the harness's spans before the call has an id have no session)
    assert [s.name for s in spans if "langfuse.session.id" in s.attributes and ENVIRONMENT_KEY not in s.attributes] == []
    assert len(session) >= 5 and {"callstate POST /calls", "handoff"} <= {s.name for s in session}
    for s in session:
        assert (s.attributes[RELEASE_KEY], s.attributes[ENVIRONMENT_KEY]) == ("f088814d1a2b", "demo"), s.name
    (root,) = [s for s in session if s.name == "callstate POST /calls"]
    assert root.parent is None and root.attributes[TRACE_NAME_KEY] == "call"
    assert [s.name for s in session if TRACE_NAME_KEY in s.attributes] == [root.name]  # the root alone names the trace
    ours = ("synapse.service", "synapse.moments")  # call-state's request spans and the moments: no agent, so no tags
    lk = [s for s in session if s.instrumentation_scope.name not in ours]
    assert {"agent_turn", "llm_request"} <= {s.name for s in lk}
    assert all(list(s.attributes[TAGS_KEY]) == ["agent:front_door", "engine:direct"] for s in lk)
    assert not [s.name for s in session if s.instrumentation_scope.name in ours and TAGS_KEY in s.attributes]
    _assert_nothing_personal(spans)


@pytest.mark.parametrize("channel,name", [("chat", "chat"), ("voice", "call")])
def test_the_trace_is_named_after_the_channel(tmp_path, labelled, monkeypatch, channel, name):
    provider, mem = masked_provider()
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), tracer_provider=provider)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/calls", json={"channel": channel}).status_code == 200
    (root,) = [s for s in mem.get_finished_spans() if s.name == "callstate POST /calls"]
    assert root.attributes[TRACE_NAME_KEY] == name and root.attributes[ENVIRONMENT_KEY] == "demo"
    _assert_nothing_personal(mem.get_finished_spans())


def test_every_traced_service_and_the_assistant_get_the_labels_from_stack_sh():
    import yaml
    from pathlib import Path
    doc = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "compose.yaml").read_text())
    # the collector forwards the assistant's spans, labels included: it sets none of its own
    traced = [n for n, s in doc["services"].items() if "LANGFUSE_HOST" in (s.get("environment") or {}) and n != "otel-collector"]
    traced.append("studio-assistant")
    assert {"callstate", "agent", "memory", "knowledge", "observer"} <= set(traced)
    for n in traced:
        env = doc["services"][n]["environment"]
        assert (env["SYNAPSE_RELEASE"], env["SYNAPSE_TRACE_ENV"]) == ("${SYNAPSE_RELEASE:-unknown}", "${SYNAPSE_TRACE_ENV:-stack}"), n
    mcp = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "compose.mcp-apps.yaml").read_text())["services"]
    for n, svc in mcp.items():
        if "LANGFUSE_HOST" in (env := svc.get("environment") or {}):
            assert (env["SYNAPSE_RELEASE"], env["SYNAPSE_TRACE_ENV"]) == ("${SYNAPSE_RELEASE:-unknown}", "${SYNAPSE_TRACE_ENV:-stack}"), n


@pytest.mark.parametrize("env,label,release,posture", [
    ({}, "f088814d1a2b3c4d5e6f", "f088814d1a2b", "stack"),
    ({"STACK_DEMO": "1"}, "", "unknown", "demo"),  # no image: unknown
    ({"STACK_DEMO": "1", "SYNAPSE_TEST_POSTURE": "1"}, "f088814d1a2b", "f088814d1a2b", "test")])
def test_stack_sh_reads_the_release_from_the_image_label_on_every_compose_call(tmp_path, env, label, release, posture):
    """stack.sh's own compose() against a fake podman that answers the revision label: the compose call sees the short commit
    and the posture, so a recreate keeps them too."""
    import os
    import subprocess
    from pathlib import Path
    text = (Path(__file__).parents[1] / "scripts" / "stack.sh").read_text()
    fns = text[text.index("compose() {"):text.index("demo_banner()")]
    b, log = tmp_path / "bin", tmp_path / "podman.log"
    b.mkdir()
    (b / "podman").write_text(f'#!/bin/sh\n[ "$1 $2" = "image inspect" ] && {{ printf "%s\\n" "{label}"; exit 0; }}\n'
                              f'echo "$SYNAPSE_RELEASE $SYNAPSE_TRACE_ENV" >> "{log}"\n')
    (b / "podman").chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STACK_", "SYNAPSE_"))} | {"PATH": f"{b}:{os.environ['PATH']}", **env}
    script = f'ROOT="/r"\nOUT="/r/results/stack"\nENV_FILE="/r/.env"\n{fns}\ncompose up -d\n'
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env=e)
    assert r.returncode == 0, r.stderr
    assert log.read_text().split() == [release, posture]
    assert trace_labels({"SYNAPSE_RELEASE": release, "SYNAPSE_TRACE_ENV": posture}) == {RELEASE_KEY: release, ENVIRONMENT_KEY: posture}
