"""callstate-3:L13: a signal is a reading per (call, turn, name). A retry is not a second one and is not counted twice."""
from test_studio_guard_policy_wiring import AGENT, guarded, peer_client


def _post(obs, cid, turn, value, name="sentiment"):
    r = obs.post(f"/calls/{cid}/signals", json={"turn": turn, "name": name, "value": value})
    assert r.status_code == 200
    return r.json()["seq"]


def _rows(w, cid):
    return [e for e in w.app.state.store.events_after(0)[0] if e["call_id"] == cid and e["kind"] == "call.signal"]


def test_a_retried_negative_sentiment_is_one_row_and_one_count(tmp_path, monkeypatch):
    w, c, cid, h, eng = guarded(tmp_path, monkeypatch, escalate_on=["sentiment_negative_twice"])
    try:
        obs = peer_client(w.app, "observer")
        first = _post(obs, cid, 1, "angry")
        assert _post(obs, cid, 1, "angry") == first  # the control client's one retry
        assert len(_rows(w, cid)) == 1 and eng.asked == []
        _post(obs, cid, 2, "frustrated")  # a second turn is a second reading
        assert eng.asked == [AGENT]
    finally:
        w.env.store.close()


def test_a_changed_value_counts_only_when_it_moves_into_a_negative_one(tmp_path, monkeypatch):
    w, c, cid, h, eng = guarded(tmp_path, monkeypatch, escalate_on=["sentiment_negative_twice"])
    try:
        obs = peer_client(w.app, "observer")
        _post(obs, cid, 1, "angry")
        _post(obs, cid, 1, "distressed")  # already counted for this turn
        assert len(_rows(w, cid)) == 2 and eng.asked == []
        _post(obs, cid, 2, "calm")
        _post(obs, cid, 2, "angry")  # calm to negative: now it counts
        assert eng.asked == [AGENT]
    finally:
        w.env.store.close()
