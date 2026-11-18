"""The tools-only export the agent worker reads instead of the console database (which holds password and invite hashes and CSRF tokens).
Only name, connector, state and the canary share and call-id allow-list of connector-backed tools leave the console, as one JSON file replaced atomically, stamped with its time.
The worker treats a missing, unreadable or old file as 'no tools' (synapse.workers.connector_tools)."""
import json
import os
import sqlite3
import time
from pathlib import Path


def write(db: Path, path: Path | str, now=time.time) -> None:
    path = Path(path)
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        rows = c.execute("SELECT name, connector, state, canary_share, canary_calls FROM tools WHERE connector IS NOT NULL ORDER BY name").fetchall()
    finally:
        c.close()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"exported_at": now(), "tools": [{"name": n, "connector": k, "state": s, "canary_share": sh, "canary_calls": json.loads(cc)} for n, k, s, sh, cc in rows]}))
    os.replace(tmp, path)
