"""Call-state forwards each observer signal to Langfuse as a score: the observer holds no Langfuse key, call-state already does.
The score carries ids, the enum value and the reason call-state masked; the target trace is call-state's own record of the call."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest
import yaml

from synapse.callstate import scores as sc
from synapse.callstate.scores import DropSink, LangfuseScoreSink, Score, langfuse_body, score_sink
from test_callstate_staff_wiring import build, new, peer_client
from test_mtls_hops import merged

ROOT = Path(__file__).resolve().parents[1]
CID, TRACE = "c" * 32, "a" * 32


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(sc, "POLL_S", 0)
    monkeypatch.setattr(sc, "RETRY_PAUSE_S", 0)


def score(name="sentiment", value="angry", turn=3, trace=TRACE, comment="raised voice"):
    return Score(CID, turn, name, value, trace, comment)


# the Langfuse body

def test_a_reading_is_a_categorical_score_on_the_call_trace_with_its_reason():
    b = langfuse_body(score())
    assert b == {"id": b["id"], "traceId": TRACE, "name": "observer.sentiment", "value": "angry", "dataType": "CATEGORICAL",
                 "comment": "raised voice"}
    assert len(b["id"]) == 32


@pytest.mark.parametrize("name, scored", [("sentiment", "observer.sentiment"), ("quality", "observer.quality"),
                                          ("guard", "observer.guard_risk")])
def test_each_signal_name_has_its_score_name(name, scored):
    assert langfuse_body(score(name))["name"] == scored


def test_a_call_without_a_trace_gets_the_score_on_its_session():
    b = langfuse_body(score(trace=None))
    assert b["sessionId"] == CID and "traceId" not in b


def test_the_id_is_stable_per_reading_so_a_resend_overwrites():
    assert langfuse_body(score())["id"] == langfuse_body(score(value="calm"))["id"]
    assert langfuse_body(score())["id"] != langfuse_body(score(turn=4))["id"]
    assert langfuse_body(score())["id"] != langfuse_body(score("quality", "weak"))["id"]


def test_an_empty_reason_is_left_out():
    assert "comment" not in langfuse_body(score(comment=""))


# the sink

def mock_sink(status=200, seen=None, **kw) -> LangfuseScoreSink:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((request.url.path, request.headers.get("authorization"), json.loads(request.content)))
        return httpx.Response(status, json={})
    return LangfuseScoreSink(httpx.AsyncClient(base_url="http://lf.test", transport=httpx.MockTransport(handler),
                                               headers={"Authorization": "Basic x"}), **kw)


def drain(sink: LangfuseScoreSink, *scores: Score) -> None:
    async def go():
        task = asyncio.create_task(sink.run())
        for s in scores:
            sink.put(s)
        for _ in range(200):
            if not sink.pending and sink.sent + sink.failed == len(scores):
                break
            await asyncio.sleep(0.005)
        task.cancel()
        await sink.aclose()
    asyncio.run(go())


def test_the_sink_posts_each_score_to_the_scores_api():
    seen = []
    sink = mock_sink(seen=seen)
    drain(sink, score(), score("quality", "weak"))
    assert [(p, a, b["name"]) for p, a, b in seen] == [("/api/public/scores", "Basic x", "observer.sentiment"),
                                                        ("/api/public/scores", "Basic x", "observer.quality")]
    assert sink.sent == 2 and sink.failed == 0


def test_a_refused_score_is_counted_and_logged_without_its_body(caplog):
    sink = mock_sink(status=400)
    drain(sink, score(comment="SECRETREASON"))
    assert sink.sent == 0 and sink.failed == 1
    assert "SECRETREASON" not in caplog.text and "status=400" in caplog.text


def test_a_down_langfuse_never_raises_into_the_drain(caplog):
    def boom(request):
        raise httpx.ConnectError("refused http://lf.test/secret-path")
    sink = LangfuseScoreSink(httpx.AsyncClient(base_url="http://lf.test", transport=httpx.MockTransport(boom)))
    drain(sink, score())
    assert sink.failed == 1 and "ConnectError" in caplog.text and "secret-path" not in caplog.text


def test_put_never_blocks_and_a_full_queue_drops_the_oldest():
    sink = mock_sink(maxlen=2)
    for t in range(3):
        sink.put(score(turn=t))
    assert sink.pending == 2 and sink.dropped == 1
    asyncio.run(sink.aclose())


def test_no_langfuse_host_gives_the_drop_sink():
    assert isinstance(score_sink({}), DropSink)


def test_a_host_without_keys_is_refused():
    with pytest.raises(ValueError):
        score_sink({"LANGFUSE_HOST": "http://lf"})


def test_a_configured_host_gives_the_langfuse_sink_with_basic_auth(tmp_path):
    key = tmp_path / "k"
    key.write_text("sk-lf-test\n")
    sink = score_sink({"LANGFUSE_HOST": "http://lf:3000", "LANGFUSE_PUBLIC_KEY": "pk-lf-test",
                       "LANGFUSE_SECRET_KEY_FILE": str(key)})
    assert isinstance(sink, LangfuseScoreSink)
    assert sink.http.headers["authorization"].startswith("Basic ")
    asyncio.run(sink.aclose())


# the route forwards

class ListSink:
    def __init__(self):
        self.out = []

    def put(self, s):
        self.out.append(s)


@pytest.fixture
def world(tmp_path, monkeypatch):
    sink = ListSink()
    app, c, _ = build(tmp_path, monkeypatch, score_sink=sink)
    call = new(c, app)
    return app, c, call, peer_client(app, "observer"), sink


def sig(obs, cid, **kw):
    return obs.post(f"/calls/{cid}/signals", json={"turn": 1, "name": "sentiment", "value": "angry", **kw})


def test_a_signal_is_forwarded_with_the_reason_call_state_masked_and_its_own_trace(world):
    app, _, call, obs, sink = world
    cid = call["call_id"]
    app.state.calls[cid]["trace_id"] = TRACE
    assert sig(obs, cid, reason="raised voice, my pin is 4821", trace_id="f" * 32).status_code == 422  # no trace from the body
    assert sig(obs, cid, reason="raised voice, my pin is 4821").status_code == 200
    [s] = sink.out
    stored = [e["data"]["reason"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]
    assert (s.call_id, s.turn, s.name, s.value, s.trace_id) == (cid, 1, "sentiment", "angry", TRACE)
    assert s.comment == stored[0] and "4821" not in s.comment


def test_a_refused_signal_forwards_nothing(world):
    app, c, call, obs, sink = world
    cid = call["call_id"]
    assert sig(peer_client(app, "agent"), cid).status_code == 403
    assert sig(obs, cid, value="ecstatic").status_code == 422
    assert sig(obs, "0" * 32).status_code == 404
    with app.state.ctx.mutate(cid) as live:
        live["state"] = "ended"
    assert sig(obs, cid).status_code == 409
    assert sink.out == []


# the observer's own spans join each call's trace (owner ruling 2026-12-08): it gets the shared tracing key as a secret file,
# never a plain secret value, in the base stack and with mTLS layered on

@pytest.mark.parametrize("services", [yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"], merged()],
                         ids=["base", "mtls"])
def test_the_observer_traces_with_the_langfuse_key_as_a_secret_file(services):
    obs = services["observer"]
    env = obs.get("environment", {})
    assert env.get("LANGFUSE_SECRET_KEY_FILE") == "/run/secrets/langfuse_secret_key" and "LANGFUSE_SECRET_KEY" not in env
    assert "langfuse_secret_key" in [s if isinstance(s, str) else s.get("source") for s in obs.get("secrets", [])]


def test_the_app_drains_its_sink_while_it_runs_and_closes_it_at_shutdown(tmp_path, monkeypatch):
    class Drained(ListSink):
        ran = closed = False

        async def run(self):
            Drained.ran = True
            await asyncio.Event().wait()

        async def aclose(self):
            Drained.closed = True

    _, c, _ = build(tmp_path, monkeypatch, score_sink=Drained())
    with c:
        assert Drained.ran and not Drained.closed
    assert Drained.closed
