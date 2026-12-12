"""callstate-4:L5: transcript POST and cut share the PATCH routes' rate windows: 429 with Retry-After, nothing written."""
from test_callstate_transcript_stream import feed, live, post, w  # noqa: F401


def test_post_is_limited_per_call_to_the_finals_window(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)  # one partial already posted at this instant
    codes = [post(c, call, "agent", f"line {i}", i + 1).status_code for i in range(20)]
    assert codes == [204] * 19 + [429]
    n = len(feed(c))
    r = post(c, call, "agent", "again", 40)
    assert r.status_code == 429 and r.headers["Retry-After"] == "1" and len(feed(c)) == n
    clk.t += 1.01
    assert post(c, call, "agent", "later", 41).status_code == 204


def test_cut_has_its_own_small_window(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    cut = lambda: c.post(f"/calls/{call['call_id']}/transcript/0/cut", headers=w(call)).status_code
    assert [cut() for _ in range(6)] == [204] * 5 + [429]
