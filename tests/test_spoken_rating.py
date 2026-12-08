"""The caller's spoken answer to the feedback question is stored once per call as a call.feedback event: a closed word map
turns it into a rating of 1 to 5, or "unrated" when it does not match. The text never leaves the worker."""
import pytest
from fake_llm import call
from session_harness import harness
from test_callstate import env, mk, worker  # noqa: F401
from test_closing_feedback import DONE, settle
from test_idle_caller import watched

from synapse.workers.closing import spoken_rating


@pytest.mark.parametrize("text,rating", [
    ("Awful", 1), ("awful.", 1), ("It was terrible", 1), ("Pretty bad", 2), ("It was okay", 3), ("Good, thanks", 4),
    ("Really helpful", 4), ("Great!", 5), ("Excellent, thank you", 5),
    ("not good", None), ("wasn't great", None), ("good but slow", None), ("", None), ("I want to check my balance", None),
])
def test_word_map(text, rating):
    assert spoken_rating(text) == rating


def feedback_events(app) -> list[dict]:
    return [e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.feedback"]


@pytest.mark.parametrize("answer,data", [("Awful", {"source": "voice", "rating": 1, "status": "rated"}),
                                         ("Can't say really", {"source": "voice", "rating": None, "status": "unrated"})])
def test_the_answer_to_the_ask_stores_one_rating_for_the_call(tmp_path, answer, data):
    h = watched(harness(tmp_path, responses=[call(DONE, "end_call"), call(answer, "end_call")]))
    h.run(DONE)
    h.run(answer)
    settle(h)
    ev = feedback_events(h.app)
    assert [e["data"] for e in ev] == [data]
    assert answer.lower() not in str(ev).lower()  # the number only, never the text


def test_no_rating_without_the_ask(tmp_path):
    h = watched(harness(tmp_path, responses=[call("Awful", "end_call")]))
    h.run("Awful")
    assert feedback_events(h.app) == []


def post(c, call_, body, headers=None):
    return c.post(f"/calls/{call_['call_id']}/rating", json=body, headers=worker(call_) if headers is None else headers)


def test_route_stores_once_needs_the_worker_and_a_closed_body(env):
    c, _, _ = env
    call_ = mk(c)
    for h in ({}, {"Authorization": f"Bearer {call_['keypad_token']}"}):
        assert post(c, call_, {"rating": 1}, headers=h).status_code == 403
    for bad in ({"rating": 0}, {"rating": 6}, {"rating": "Awful"}, {"rating": 1, "text": "Awful"}):
        assert post(c, call_, bad).status_code == 422
    assert post(c, call_, {"rating": 2}).status_code == 204
    assert post(c, call_, {"rating": 5}).status_code == 204  # a repeat (a retried post) adds nothing
    ev = [e for e in c.app.state.store.events_after(0)[0] if e["kind"] == "call.feedback"]
    assert [e["data"] for e in ev] == [{"source": "voice", "rating": 2, "status": "rated"}]
