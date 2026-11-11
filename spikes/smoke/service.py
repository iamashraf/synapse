"""Smoke helper: the real call-state app with the real dispatcher, plus a test-only dump of worker tokens
(so run.mjs can read state and grep logs for them). Throwaway; never part of the service."""
import json
import sys
import threading
import time
from pathlib import Path

import uvicorn

from synapse.callstate.app import create_app

out = Path(sys.argv[1])
app = create_app(audit_path=str(out / "audit.jsonl"))


def dump():
    while True:
        (out / "secrets.json").write_text(json.dumps({k: v["worker_token"] for k, v in list(app.state.calls.items())}))
        # test-only view of the fake bank for the voice runner
        (out / "cards.json").write_text(json.dumps(app.state.bank.execute("SELECT card_id,status FROM cards").fetchall()))
        time.sleep(0.3)


threading.Thread(target=dump, daemon=True).start()
uvicorn.run(app, host="127.0.0.1", port=8800, log_level="info")
