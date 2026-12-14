"""callstate-2:L3: a call never waits for the flows lock; a changed set is adopted on a thread."""
import os
import time

from flow_registry_fixtures import EXAMPLE_V2, add, publish
from test_callstate_flow_admin import H, hold_lock, make
import pytest


def test_a_call_after_a_change_does_not_wait_and_the_set_is_adopted_in_the_background(tmp_path, monkeypatch, clock_bound):
    from synapse.callstate import flowsnap
    app, c, root, prompts = make(tmp_path, monkeypatch)
    add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    monkeypatch.setattr(flowsnap, "FLOWS_LOCK_WAIT", 5.0)  # a call that waited would take this long
    release, t = hold_lock(root)
    try:
        os.utime(root / "registry.json", None)
        t0 = time.monotonic()
        assert c.post("/calls").status_code == 200
        assert not clock_bound or time.monotonic() - t0 < 2
    finally:
        release.set()
        t.join()
    for _ in range(300):  # the thread gets the lock once the writer lets go
        if not app.state.flows._kick.locked():
            break
        time.sleep(0.02)
    assert c.get("/staff/flows/adopted", headers=H).json()["verified"] is True
