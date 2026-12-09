"""Call-state's record of what the observers did: per-line coverage, the post-call review's input and result, who may post
them, masking, and that both reach the staff explain read."""
import pytest

from synapse.callstate.scores import Score, langfuse_body

from test_callstate_staff_wiring import H, new, peer_client, w
from test_interventions import Room, build


@pytest.fixture
def world(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch, dispatcher=Room())
    call = new(c, app)
    return app, c, call, peer_client(app, "observer")


def end(c, call):
    assert c.post(f"/calls/{call['call_id']}/end", headers=w(call)).status_code in (200, 204)


GOOD = {"status": "ok", "summary": "Caller lost a card ending 4821; the agent froze it.", "quality": 4, "quality_by": "done",
        "went_well": ["froze the card quickly"], "went_badly": ["asked for the pin 1234 twice"],
        "questions": [{"turn": 1, "about": "why the agent read 5555 aloud"}], "model": "claude-haiku-5-5",
        "input_tokens": 900, "output_tokens": 120, "cost_usd": 0.00015}


@pytest.mark.parametrize("peer", ["agent", "console", "ops", "browser", None])
def test_only_the_observer_writes_coverage_and_reviews_and_reads_review_input(world, peer):
    app, c, call, _ = world
    pc, cid = peer_client(app, peer), call["call_id"]
    assert pc.post(f"/calls/{cid}/coverage", json={"items": [{"observer": "guard", "turn": 1, "status": "ok"}]}).status_code == 403
    assert pc.get(f"/calls/{cid}/review-input").status_code == 403
    assert pc.post(f"/calls/{cid}/post-call-review", json=GOOD).status_code == 403


def test_coverage_is_one_row_per_observer_and_line_and_shows_in_the_staff_explain(world):
    app, c, call, obs = world
    cid = call["call_id"]
    items = [{"observer": "guard", "turn": 1, "status": "timeout"}, {"observer": "sentiment", "turn": 1, "status": "ok"}]
    assert obs.post(f"/calls/{cid}/coverage", json={"items": items}).status_code == 204
    assert obs.post(f"/calls/{cid}/coverage", json={"items": [{"observer": "guard", "turn": 1, "status": "ok"}]}).status_code == 204
    end(c, call)  # an ended call still takes a late report
    assert obs.post(f"/calls/{cid}/coverage", json={"items": [{"observer": "quality", "turn": 2, "status": "spend_cap"}]}).status_code == 204
    got = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]
    assert got == {"coverage": [{"observer": "guard", "turn": 1, "status": "ok"}, {"observer": "sentiment", "turn": 1, "status": "ok"},
                                {"observer": "quality", "turn": 2, "status": "spend_cap"}], "review": None, "quality": [],
                   "signals": [], "interventions": []}


@pytest.mark.parametrize("item", [{"observer": "reviewer", "turn": 1, "status": "ok"}, {"observer": "guard", "turn": -1, "status": "ok"},
                                  {"observer": "guard", "turn": 1, "status": "fine"}, {"observer": "guard", "turn": 1, "status": "ok", "x": 1}])
def test_coverage_outside_the_closed_values_is_refused(world, item):
    _, _, call, obs = world
    assert obs.post(f"/calls/{call['call_id']}/coverage", json={"items": [item]}).status_code == 422


def test_review_input_is_an_ended_calls_masked_lines_and_closed_decisions(world):
    app, c, call, obs = world
    cid = call["call_id"]
    r = c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "my card 4111 1111 1111 1111 is gone", "seq": 1}, headers=w(call))
    assert r.status_code == 204
    assert obs.get(f"/calls/{cid}/review-input").status_code == 409  # still live
    end(c, call)
    body = obs.get(f"/calls/{cid}/review-input").json()
    assert [(l["who"], l["seq"]) for l in body["lines"]] == [("caller", 1)]
    assert "4111" not in body["lines"][0]["text"] and body["decisions_state"] == "ok"
    assert all(set(d) <= {"at", "action", "outcome", "reason", "rules", "step"} for d in body["decisions"])


def test_a_review_is_masked_stored_once_scored_and_shown(world):
    app, c, call, obs = world
    cid = call["call_id"]
    assert obs.post(f"/calls/{cid}/post-call-review", json=GOOD).status_code == 409  # still live
    end(c, call)
    sent = []
    app.state.ctx.scores.put = sent.append  # the Langfuse sink
    assert obs.post(f"/calls/{cid}/post-call-review", json=GOOD).status_code == 204
    assert obs.post(f"/calls/{cid}/post-call-review", json={**GOOD, "quality": 1}).status_code == 204  # never replaced
    review = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]["review"]
    text = str(review)
    assert review["status"] == "ok" and review["quality"] == 4 and review["cost_usd"] == 0.00015
    assert not any(n in text for n in ("4821", "1234", "5555"))
    [s] = sent
    assert (s.name, s.value, s.call_id) == ("review", "4", cid) and "4821" not in s.comment
    assert langfuse_body(s)["dataType"] == "NUMERIC" and langfuse_body(s)["value"] == 4.0


def test_a_long_summary_keeps_its_600_characters(world):
    app, c, call, obs = world
    end(c, call)
    assert obs.post(f"/calls/{call['call_id']}/post-call-review", json={**GOOD, "summary": "word " * 200}).status_code == 204
    review = peer_client(app, "console").get(f"/staff/calls/{call['call_id']}/explain", headers=H).json()["observers"]["review"]
    assert len(review["summary"]) == 600 and len(review["went_well"][0]) <= 160


def test_a_review_that_did_not_run_says_why_and_carries_no_text(world):
    app, c, call, obs = world
    cid = call["call_id"]
    end(c, call)
    assert obs.post(f"/calls/{cid}/post-call-review", json={"status": "spend_cap", "summary": "x"}).status_code == 422
    assert obs.post(f"/calls/{cid}/post-call-review", json={"status": "ok"}).status_code == 422  # ok needs a score
    assert obs.post(f"/calls/{cid}/post-call-review", json={"status": "spend_cap"}).status_code == 204
    review = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]["review"]
    assert review["status"] == "spend_cap" and review["summary"] == ""
    assert obs.post(f"/calls/{cid}/post-call-review", json=GOOD).status_code == 204  # a later run that worked replaces it
    assert peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]["review"]["status"] == "ok"


def test_a_categorical_score_body_is_unchanged():
    b = langfuse_body(Score("c", 1, "sentiment", "angry", None))
    assert (b["dataType"], b["value"]) == ("CATEGORICAL", "angry")


def test_a_review_keeps_turn_numbers_and_opening_hours_but_not_a_pin(world):
    app, c, call, obs = world
    cid = call["call_id"]
    end(c, call)
    text = "Weak answer at turn 3. The branch opens 9am-5pm.\nThe agent said the pin 4821."
    assert obs.post(f"/calls/{cid}/post-call-review", json={**GOOD, "summary": text, "went_badly": ["unclear at turn 3"]}).status_code == 204
    review = peer_client(app, "console").get(f"/staff/calls/{cid}/explain", headers=H).json()["observers"]["review"]
    assert "at turn 3" in review["summary"] and "9am-5pm" in review["summary"] and "4821" not in review["summary"]
    assert review["went_badly"] == ["unclear at turn 3"]
