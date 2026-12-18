"""The call-record read takes the write lock, and must: the read itself can write (lazy expiry, review timeout) and a
worker judges the verification tier from its answer. These hold that guarantee against anyone moving it off the lock."""
import threading

from test_callstate_concurrency import T
from test_callstate_store import client, make_app, mk, to_lost_card, worker


def read(app, call, out):
    r = client(app).get(f"/calls/{call['call_id']}/record", headers=worker(call))
    out.append((r.status_code, r.json().get("tier")))


def test_a_read_behind_an_open_tier_change_answers_with_the_new_tier(tmp_path):
    app = make_app(tmp_path)
    call, out = mk(app), []
    reader = threading.Thread(target=read, args=(app, call, out), daemon=True)
    with app.state.ctx.mutate(call["call_id"]) as c:
        c["record"].tier = "verified"
        reader.start()
        reader.join(0.5)
        assert reader.is_alive()  # it waits for the writer; it never answers from the copy before it
    reader.join(T)
    assert out == [(200, "verified")]


def test_readers_racing_on_an_overdue_step_expire_it_once(tmp_path):
    now = [1000.0]
    app = make_app(tmp_path, clock=lambda: now[0])
    call, out, n = mk(app), [], 6
    to_lost_card(app, call)
    now[0] += 1801
    start = threading.Barrier(n)

    def go():
        start.wait(T)
        read(app, call, out)
    threads = [threading.Thread(target=go, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(T)
    part = app.state.calls[call["call_id"]]["flow"]
    assert out == [(200, "strong_verified")] * n
    assert [e["step"] for e in part["trace"]].count("bye") == 1 and part["pos"]["step"] == "bye"
