"""A call-state process that dies on purpose, for tests/test_callstate_store.py. Not a test.

usage: crash_child.py DB STOP    STOP is one of request, confirm, after_claim, mid_tx, post_commit
It runs a lost-card call up to the freeze, then kills itself (exit 9, no cleanup, as SIGKILL would) at STOP."""
import json
import os
import sys

from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.callstate.store import Store

ORIGIN = "http://127.0.0.1:8800"
db, stop = sys.argv[1], sys.argv[2]


class Dispatcher:
    def dispatch(self, *a):
        pass


def die():
    os._exit(9)


app = create_app(dispatcher=Dispatcher(), audit_path=db + ".audit", state_db=db)
c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
call = c.post("/calls").json()
cid = call["call_id"]
wt = app.state.calls[cid]["worker_token"]
w = {"Authorization": f"Bearer {wt}", "X-Caller-Sid": "PA_first"}
c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=w)
print(json.dumps({"call_id": cid, "worker_token": wt, "keypad_token": call["keypad_token"]}), flush=True)
c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
       headers={"X-Keypad-Token": call["keypad_token"]})
c.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=w)
c.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=w)
c.post(f"/calls/{cid}/action/request_freeze", json={"card": "card-1"}, headers=w)
if stop == "request":
    die()
c.post(f"/calls/{cid}/action/confirm_freeze", json={"card": "card-1"}, headers=w)
if stop == "confirm":
    die()
if stop == "after_claim":  # the write lock is held and the row claimed, nothing else written
    real_claim = Store.claim
    Store.claim = lambda self, *a: (real_claim(self, *a), print("dying after the claim", flush=True), die())
elif stop == "mid_tx":  # the bank row and the call row are written, the commit is not
    real_save = Store.save_call
    Store.save_call = lambda self, call, *a: (real_save(self, call, *a), print("dying mid-transaction", flush=True), die())
else:  # committed, the answer never sent
    real_tx = Store.tx

    class After:
        def __init__(self, cm):
            self.cm = cm

        def __enter__(self):
            return self.cm.__enter__()

        def __exit__(self, *a):
            r = self.cm.__exit__(*a)
            die()
            return r

    Store.tx = lambda self: After(real_tx(self))
c.post(f"/calls/{cid}/action/freeze_card", json={"card": "card-1"}, headers=w)
die()
