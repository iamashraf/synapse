"""callstate-4:L9: the event caps are enforced on every TRIM_EVERY-th write, not on each one."""
from synapse.callstate import store as store_mod
from synapse.callstate.store import Store


def test_the_cap_is_trimmed_on_every_nth_write(tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "EVENT_CAP", 2)
    monkeypatch.setattr(store_mod, "TRIM_EVERY", 3)
    s = Store(str(tmp_path / "s.db"))
    row = {"call_id": "c1", "trace_id": None, "at": "2026-12-06T00:00:00Z", "kind": "call.step", "data": {}}
    counts = []
    for _ in range(6):
        s.add_events([row])
        counts.append(s.conn.execute("SELECT COUNT(*) FROM call_events").fetchone()[0])
    assert counts == [1, 2, 2, 3, 4, 2]  # the trim keeps the newest EVENT_CAP, and runs on the 3rd and 6th write only
