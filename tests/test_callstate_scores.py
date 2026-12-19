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
from test_callstate_staff_wiring import STAFF, build, new, peer_client, w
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


# the guard's verdict and the console's human scorecard use the same sink

def flag(c, call, **body):
    return c.post(f"/calls/{call['call_id']}/guard_flag", json=body, headers=w(call))


def test_a_guard_lock_is_one_categorical_score_on_the_call_trace_and_a_repeat_is_not_a_second(world):
    app, c, call, _, sink = world
    cid = call["call_id"]
    app.state.calls[cid]["trace_id"] = TRACE
    assert flag(c, call, kind="other", turn=4, rules=["override"]).status_code == 204
    assert flag(c, call, kind="other", turn=5).status_code == 204  # already locked: no new verdict
    [s] = sink.out
    assert (s.call_id, s.turn, s.name, s.value, s.trace_id, s.comment) == (cid, 4, "guard_verdict", "lock", TRACE, "")
    b = langfuse_body(s)
    assert (b["name"], b["value"], b["dataType"], b["traceId"]) == ("guard.verdict", "lock", "CATEGORICAL", TRACE) and "comment" not in b
    assert b["metadata"] == {"revision": 1, "supersedes": None, "source": "call-state guard_flag"}


def test_a_lock_and_an_escalate_of_one_turn_have_two_ids_and_a_resend_has_one():
    lock, esc = (Score(CID, 0, "guard_verdict", v, TRACE, key=v) for v in ("lock", "escalate"))
    assert langfuse_body(lock)["id"] != langfuse_body(esc)["id"]
    assert langfuse_body(lock)["id"] == langfuse_body(Score(CID, 0, "guard_verdict", "lock", TRACE, key="lock"))["id"]
    assert langfuse_body(score())["id"] == langfuse_body(Score(CID, 3, "sentiment", "calm", TRACE))["id"]  # keyless ids unchanged


def console(app):
    return peer_client(app, "console")


def staff_post(c, cid, body, who="sup-0001"):
    body = {"revision": 1, **body} if "scores" in body else body
    return c.post(f"/staff/calls/{cid}/review-scores", json=body,
                  headers={"X-Staff-Token": STAFF, **({"X-Staff-Id": who, "X-Staff-Role": "supervisor"} if who else {})})


def test_a_scorecard_becomes_one_score_per_item_named_review_human(world):
    app, c, call, _, sink = world
    cid = call["call_id"]
    app.state.calls[cid]["trace_id"] = TRACE
    assert staff_post(console(app), cid, {"scores": {"policy": "yes", "tone": "no"}}).status_code == 200
    assert [(s.name, s.value, s.trace_id, s.comment) for s in sink.out] == [("review_human_policy", "yes", TRACE, ""), ("review_human_tone", "no", TRACE, "")]
    assert dict(sink.out[0].metadata) == {"revision": 1, "supersedes": None, "scorer": "sup-0001", "role": "supervisor"}
    b = langfuse_body(sink.out[0])
    assert (b["name"], b["dataType"]) == ("review.human.policy", "CATEGORICAL")
    assert langfuse_body(sink.out[0])["metadata"]["scorer"] == "sup-0001"


def test_a_rescore_is_a_new_score_that_names_what_it_supersedes_and_a_retry_is_the_same_id(world):
    app, c, call, _, sink = world
    cid = call["call_id"]
    card = {"scores": {"tone": "yes"}}
    for rev in (1, 1, 2):
        assert console(app).post(f"/staff/calls/{cid}/review-scores", json={**card, "revision": rev},
                                 headers={"X-Staff-Token": STAFF, "X-Staff-Id": "adm-0002", "X-Staff-Role": "admin"}).status_code == 200
    bodies = [langfuse_body(s) for s in sink.out]
    assert bodies[0]["id"] == bodies[1]["id"] != bodies[2]["id"]
    assert [(b["metadata"]["revision"], b["metadata"]["supersedes"], b["metadata"]["scorer"]) for b in (bodies[0], bodies[2])] == [(1, None, "adm-0002"), (2, 1, "adm-0002")]
    assert all("latest" not in b["metadata"] for b in bodies)


def test_the_scorer_comes_from_the_identity_never_the_body(world):
    app, _, call, _, sink = world
    cid = call["call_id"]
    assert staff_post(console(app), cid, {"scores": {"tone": "yes"}, "scorer": "adm-9999"}).status_code == 422
    assert staff_post(console(app), cid, {"scores": {"tone": "yes"}}, who=None).status_code == 403
    assert staff_post(console(app), cid, {"scores": {"tone": "yes"}}, who="not an id").status_code == 403
    assert staff_post(console(app), cid, {"scores": {"tone": "yes"}, "revision": 0}).status_code == 422
    assert sink.out == []


@pytest.mark.parametrize("body", [{}, {"scores": {}}, {"scores": {"tone": "great"}}, {"scores": {"mood": "yes"}},
                                  {"scores": {"tone": "yes"}, "comment": "card 4111 1111 1111 1111"}])
def test_a_scorecard_with_free_text_or_an_unknown_item_forwards_nothing(world, body):
    app, _, call, _, sink = world
    assert staff_post(console(app), call["call_id"], body).status_code == 422
    assert sink.out == []


def test_a_scorecard_needs_the_console_the_staff_token_and_a_known_call(world):
    app, c, call, _, sink = world
    ok = {"scores": {"tone": "yes"}}
    assert staff_post(peer_client(app, "agent"), call["call_id"], ok).status_code == 403
    assert console(app).post(f"/staff/calls/{call['call_id']}/review-scores", json={**ok, "revision": 1}).status_code == 403
    assert staff_post(console(app), "0" * 32, ok).status_code == 404
    assert sink.out == []


def test_the_human_items_match_the_consoles_scorecard():
    from synapse.console.reviews_api import ITEMS
    assert sc.HUMAN_ITEMS == ITEMS
