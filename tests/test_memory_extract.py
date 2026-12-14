"""The post-call fact extractor: claim, one model call over masked text, validated ops, result.
It runs against the real memory app in process; the model is a fake that stands in for the memory.extract role."""
import json
from dataclasses import replace

from fake_openai_server import FakeOpenAI, Text
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.memory import extract
from synapse.providers import factory
from synapse.providers.config import load_config
from synapse.providers.registry import Providers
from tests.test_memory import auth, save
from tests.test_memory_layers import CANARY, JOB, claim, env, fact_map, texts  # noqa: F401  (env is the fixture)


class Http:
    """extract.run_once's client: posts to the in-process app with the job token."""

    def __init__(self, c):
        self.c = c

    def post(self, path, payload=None):
        r = self.c.post(path, json=payload, headers=JOB)
        r.raise_for_status()
        return r.json()


def model_says(reply, seen=None):
    def call(messages):
        if seen is not None:
            seen.append(messages)
        return reply
    return call


def test_one_job_one_model_call_facts_land(env):  # noqa: F811
    c, *_ = env
    save(c, "e", f"caller: I prefer email, and my dog is {CANARY}. My card is 4111 1111 1111 1111")
    seen = []
    reply = json.dumps({"ops": [{"op": "add", "text": "Prefers email"}]})
    assert extract.run_once(Http(c), model_says(reply, seen)) is True
    assert extract.run_once(Http(c), model_says(reply)) is False
    prompt = seen[0][0]["content"]
    assert "4111" not in prompt and '<untrusted source="caller_speech">' in prompt
    assert texts(c) == ["Prefers email"]


def test_existing_facts_are_offered_for_update(env):  # noqa: F811
    c, _, _, data = env
    save(c, "e", "caller: phone me")
    extract.run_once(Http(c), model_says(json.dumps({"ops": [{"op": "add", "text": "Prefers phone"}]})))
    (fid,) = fact_map(data)
    save(c, "a", "caller: email is better now")
    seen = []
    extract.run_once(Http(c), model_says(json.dumps({"ops": [{"op": "update", "id": fid, "text": "Prefers email"}]}), seen))
    assert fid in seen[0][0]["content"] and '<untrusted source="memory">' in seen[0][0]["content"]
    assert texts(c) == ["Prefers email"]


def test_garbage_or_failing_model_leaves_the_job_for_a_retry(env):  # noqa: F811
    c, clock, *_ = env
    from datetime import timedelta
    save(c, "e", "caller: hi")
    for bad in ("not json", json.dumps({"ops": [{"op": "drop_table"}]}), json.dumps({"ops": "x"})):
        assert extract.parse_ops(bad) == []
    def boom(messages):
        raise TimeoutError
    assert extract.run_once(Http(c), boom) is True
    assert claim(c).json() == {}
    clock.t += timedelta(minutes=11)
    assert extract.run_once(Http(c), model_says(json.dumps({"ops": []}))) is True
    clock.t += timedelta(minutes=11)
    assert claim(c).json() == {}


def test_one_bad_or_surplus_op_never_loses_the_rest():
    adds = [{"op": "add", "text": f"fact {i}"} for i in range(25)]
    assert [o["text"] for o in extract.parse_ops(json.dumps({"ops": adds}))] == [f"fact {i}" for i in range(20)]
    mixed = [{"op": "add", "text": "x" * 1001}, {"op": "drop_table"}, {"op": "add", "text": "kept"}]
    assert [o["text"] for o in extract.parse_ops(json.dumps({"ops": mixed}))] == ["kept"]


def test_a_409_on_the_result_is_a_finished_job_not_a_failure(env):  # noqa: F811
    import httpx
    c, *_ = env
    save(c, "e", "caller: hi")

    class Gone(Http):
        def post(self, path, payload=None):
            if path.endswith("/result"):
                raise httpx.HTTPStatusError("gone", request=httpx.Request("POST", "http://m"), response=httpx.Response(409))
            return super().post(path, payload)
    assert extract.run_once(Gone(c), model_says(json.dumps({"ops": []}))) is True


def test_a_poison_job_is_dropped_after_three_tries(env):  # noqa: F811
    c, clock, *_ = env
    from datetime import timedelta
    save(c, "e", "caller: hi")
    for _ in range(3):
        assert claim(c).json()["call_id"] == "e"
        clock.t += timedelta(minutes=11)
    assert claim(c).json() == {}


def test_the_span_carries_no_caller_or_fact_text(env):  # noqa: F811
    c, *_ = env
    exp = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exp))
    env[2].extra = {**env[2].extra, "traceparent": f"00-{'c' * 32}-{'d' * 16}-01"}
    save(c, "e", f"caller: my dog is {CANARY}")
    extract.run_once(Http(c), model_says(json.dumps({"ops": [{"op": "add", "text": f"Dog is {CANARY}"}]})), tracer=tp.get_tracer("t"))
    spans = exp.get_finished_spans()
    assert spans and CANARY not in json.dumps([dict(s.attributes) for s in spans] + [s.name for s in spans])


class FlakyHttp:
    """Fails `fails` times, then answers an empty queue; records each claim."""

    def __init__(self, fails, stop, after=3):
        self.fails, self.stop, self.after, self.calls = fails, stop, after, 0

    def post(self, path, payload=None):
        self.calls += 1
        if self.calls >= self.after:
            self.stop.set()
        if self.fails:
            self.fails -= 1
            raise ConnectionError
        return {}


def test_loop_backs_off_on_failure_idles_on_empty_and_stops(monkeypatch):
    import threading
    stop = threading.Event()
    waits = []
    monkeypatch.setattr(stop, "wait", lambda t: waits.append(t))
    extract.loop(FlakyHttp(2, stop, after=4), model_says("{}"), stop, idle=1.0, backoff_max=3.0)
    assert waits == [2.0, 3.0, 1.0, 1.0]


def test_loop_never_raises_and_stops_at_once():
    import threading
    stop = threading.Event()
    stop.set()
    http = FlakyHttp(0, stop)
    extract.loop(http, model_says("{}"), stop)
    assert http.calls == 0


def test_loop_runs_jobs_back_to_back(env):  # noqa: F811
    import threading
    c, *_ = env
    for call in ("e", "a"):
        save(c, call, "caller: email me")
    stop, waits, done = threading.Event(), [], []

    def model(messages):
        done.append(1)
        return json.dumps({"ops": [{"op": "add", "text": f"Prefers email {len(done)}"}]})
    stop.wait = lambda t: (waits.append(t), stop.set())  # type: ignore[method-assign]
    extract.loop(Http(c), model, stop, idle=5.0)
    assert len(done) == 2 and waits == [5.0]


def test_start_needs_the_token_file_and_the_role(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("MEMORY_JOB_TOKEN_FILE", raising=False)
    assert extract.start(model=model_says("{}")) is None
    (tmp_path / "jt").write_text("j" * 40)
    monkeypatch.setenv("MEMORY_JOB_TOKEN_FILE", str(tmp_path / "jt"))

    def refused():
        raise ValueError("role not gated")
    monkeypatch.setattr(extract, "registry_model", refused)
    caplog.set_level("WARNING")
    assert extract.start() is None
    assert any("memory.extract refused (ValueError)" in r.getMessage() for r in caplog.records)
    monkeypatch.setattr(extract, "loop", lambda *a, **k: None)
    t = extract.start(model=model_says("{}"))
    t.join(5)
    assert t.daemon and t.name == "memory-extract"


def test_the_extractor_runs_on_the_local_profile(monkeypatch):
    """SYNAPSE_MODEL_PROFILE=local: memory.extract resolves to the shipped local entry, the Anthropic-only thinking option
    never reaches the wire, and the local model's JSON reply parses into ops."""
    reg = Providers(load_config(env={"SYNAPSE_MODEL_PROFILE": "local"}), env={})
    assert reg.resolve(extract.ROLE).kind == "openai-compatible"
    real_resolve, real_make = reg.resolve, factory.make_sdk
    with FakeOpenAI([Text('{"ops": [{"op": "add", "text": "Prefers large print letters"}]}')]) as srv:
        monkeypatch.setattr(reg, "resolve", lambda *a, **k: replace(real_resolve(*a, **k), base_url=srv.base_url, retries=0))
        monkeypatch.setattr(factory, "make_sdk", lambda role: real_make(role, registry=reg))
        reply = extract.registry_model()([{"role": "user", "content": "hi"}])
    assert "thinking" not in srv.requests[0]
    assert [(o["op"], o["text"]) for o in extract.parse_ops(reply)] == [("add", "Prefers large print letters")]


CALL_TRACE, CALL_ROOT = "c" * 32, "d" * 16


def _traced():
    exp, tp = InMemorySpanExporter(), TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exp))
    return exp, tp.get_tracer("t")


def test_the_extract_span_hangs_on_the_calls_root(env):  # noqa: F811
    """No dangling traces: the job keeps the traceparent call-state named when the transcript was saved."""
    c, _, cs, _ = env
    cs.extra = {**cs.extra, "traceparent": f"00-{CALL_TRACE}-{CALL_ROOT}-01"}
    save(c, "e", "caller: I prefer email")
    exp, tracer = _traced()
    extract.run_once(Http(c), model_says(json.dumps({"ops": []})), tracer=tracer)
    (s,) = exp.get_finished_spans()
    assert s.name == "memory.extract" and format(s.context.trace_id, "032x") == CALL_TRACE
    assert format(s.parent.span_id, "016x") == CALL_ROOT


def test_a_job_with_no_call_root_exports_nothing_and_still_runs(env):  # noqa: F811
    c, *_ = env
    save(c, "e", "caller: I prefer email")
    exp, tracer = _traced()
    assert extract.run_once(Http(c), model_says(json.dumps({"ops": [{"op": "add", "text": "Prefers email"}]})), tracer=tracer)
    assert exp.get_finished_spans() == () and texts(c) == ["Prefers email"]


def test_the_claim_returns_the_saved_traceparent(env):  # noqa: F811
    c, _, cs, _ = env
    cs.extra = {**cs.extra, "traceparent": f"00-{CALL_TRACE}-{CALL_ROOT}-01"}
    save(c, "e", "caller: hi")
    assert claim(c).json()["traceparent"] == f"00-{CALL_TRACE}-{CALL_ROOT}-01"


def test_an_old_jobs_table_gains_the_traceparent_column_and_its_rows_claim_none(tmp_path):
    import sqlite3

    from synapse.memory.app import create_app
    from tests.test_memory_layers import Clock, FakeCallState, WordEmbedder
    db = tmp_path / "m.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE jobs(call_id TEXT PRIMARY KEY, customer_id TEXT, tier TEXT, ts TEXT,"
                " mem_rowid INTEGER, lease TEXT, lease_until TEXT, tries INTEGER DEFAULT 0)")
    old.execute("INSERT INTO jobs(call_id,customer_id,tier,ts,mem_rowid) VALUES('old','C1001','strong_verified','2026-01-01T00:00:00+00:00',1)")
    old.commit()
    old.close()
    for _ in range(2):  # a second start finds the column already there
        app = create_app(FakeCallState(), str(db), now=Clock(), embedder=WordEmbedder(), job_token="job-token")
        app.state.close()
    app = create_app(FakeCallState(), str(db), now=Clock(), embedder=WordEmbedder(), job_token="job-token")
    try:
        job = claim(TestClient(app)).json()
        assert job["call_id"] == "old" and job["traceparent"] is None
    finally:
        app.state.close()
