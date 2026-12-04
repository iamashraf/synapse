"""POST /calls/{id}/partial: a live line still being spoken. Event row only (never the record), one per speaker, masked
again on write, dropped by the final line of its segment in the same transaction."""
import json

from tests.test_callstate_staff_wiring import H, build, new, w


def partial(c, call, who="agent", seg="aaa", rev=0, text="hello there ", held=False, headers=None):
    return c.post(f"/calls/{call['call_id']}/partial", json={"who": who, "seg": seg, "rev": rev, "text": text, "held": held},
                  headers=w(call) if headers is None else headers)


def final(c, call, who="agent", text="hello there", seq=0, **extra):
    return c.post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": text, "seq": seq, **extra}, headers=w(call))


def rows(app, call):
    return [e for e in app.state.store.events_after(0, 1000)[0] if e["call_id"] == call["call_id"] and e["kind"] == "call.transcript_partial"]


def detail(c, call):
    return c.get(f"/staff/calls/{call['call_id']}", headers=H).json()


def test_a_partial_is_an_event_row_never_a_record_line(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert partial(c, call).status_code == 204
    assert detail(c, call)["transcript"] == []
    [r] = rows(app, call)
    assert r["data"] == {"who": "agent", "seg": "aaa", "rev": 0, "text": "hello there", "held": False, "channel": "voice"}
    assert detail(c, call)["partials"] == [{"who": "agent", "seg": "aaa", "rev": 0, "text": "hello there", "held": False}]


def test_call_state_masks_a_raw_partial_again(tmp_path, monkeypatch):
    """Defence in depth: a worker that sent raw digits, a number word or its own token still stores none of them."""
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert partial(c, call, who="caller", text=f"my pin is 4 8 two one ok {call['worker_token']} done ").status_code == 204
    text = rows(app, call)[0]["data"]["text"]
    assert not any(ch.isdigit() for ch in text) and "two" not in text and call["worker_token"][:8] not in text
    feed = c.get("/staff/events?after=0&limit=500", headers=H).json()["items"]
    assert not any(ch.isdigit() for e in feed if e["kind"] == "call.transcript_partial" for ch in e["data"]["text"])


def test_one_row_per_speaker_and_a_stale_rev_is_ignored(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    for rev in range(3):
        assert partial(c, call, rev=rev, text="one more word " * (rev + 1)).status_code == 204
    assert partial(c, call, who="caller", seg="bbb").status_code == 204
    assert partial(c, call, rev=1, text="stale ").status_code == 204  # older rev of the same segment: nothing written
    got = {r["data"]["who"]: r["data"]["rev"] for r in rows(app, call)}
    assert got == {"agent": 2, "caller": 0} and len(rows(app, call)) == 2


def test_the_final_replaces_its_partial_in_one_step(tmp_path, monkeypatch):
    """P6: after the final with seg, no partial row for that speaker remains, the final carries seg and truncated, and a
    late partial for that seg is refused."""
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    partial(c, call, text="I can explain the ")
    partial(c, call, who="caller", seg="ccc", text="wait ")
    assert final(c, call, text="I can explain", seg="aaa", truncated=True).status_code == 204
    assert [r["data"]["who"] for r in rows(app, call)] == ["caller"]
    d = detail(c, call)
    assert [p["who"] for p in d["partials"]] == ["caller"]
    assert d["transcript"][0]["truncated"] is True and d["transcript"][0]["text"] == "I can explain"
    ev = [e for e in c.get("/staff/events?after=0&limit=500", headers=H).json()["items"] if e["kind"] == "call.transcript"][-1]
    assert ev["data"]["seg"] == "aaa" and ev["data"]["truncated"] is True
    assert partial(c, call, rev=9, text="the unspoken rest ").status_code == 409


def test_a_final_without_seg_still_drops_its_speakers_partial(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    partial(c, call)
    assert final(c, call).status_code == 204
    assert rows(app, call) == [] and detail(c, call)["partials"] == []


def test_rate_limit_is_per_call(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call, other = new(c, app), new(c, app)
    codes = [partial(c, call, rev=i).status_code for i in range(11)]
    assert codes[:10] == [204] * 10 and codes[10] == 429
    assert partial(c, other).status_code == 204


def test_refused_without_the_calls_worker_token_or_after_the_end(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call, other = new(c, app), new(c, app)
    assert partial(c, call, headers={"X-Caller-Sid": "PA_first"}).status_code in (401, 403)
    assert partial(c, call, headers=w(other)).status_code in (401, 403)  # another call's worker
    assert partial(c, call, headers=H).status_code in (401, 403)  # staff cannot write
    assert partial(c, call, headers={**w(call), "X-Caller-Sid": "PA_other"}).status_code in (403, 409)
    assert rows(app, call) == []
    partial(c, call)
    app.state.finish(app.state.calls[call["call_id"]], "hangup", "hangup")
    assert rows(app, call) == []  # the end deletes the call's partial rows
    assert partial(c, call, rev=5).status_code == 409


def test_bad_bodies_are_422(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    for body in ({"seg": "AB1"}, {"seg": "a" * 17}, {"who": "system"}, {"rev": -1}, {"text": "x" * 2001}, {"extra": 1}):
        b = {"who": "agent", "seg": "aaa", "rev": 0, "text": "hi ", "held": False, **body}
        assert c.post(f"/calls/{call['call_id']}/partial", json=b, headers=w(call)).status_code == 422, body
    assert final(c, call, seg="12ab").status_code == 422


def test_a_partial_older_than_ten_seconds_leaves_the_snapshot(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    partial(c, call)
    assert detail(c, call)["partials"] != []
    with app.state.store.tx():
        app.state.store.conn.execute("UPDATE call_events SET at='2000-01-01T00:00:00Z' WHERE kind='call.transcript_partial'")
    assert detail(c, call)["partials"] == []


def test_the_record_and_export_never_hold_a_partial(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    partial(c, call, text="still talking ")
    assert "still talking" not in json.dumps(app.state.calls[call["call_id"]]["transcript"])
