#!/usr/bin/env python3
"""Read-only: after a demo take, check that Langfuse holds every expected span name for one call. Exit 1 when one is missing.

    LANGFUSE_HOST=... LANGFUSE_PUBLIC_KEY=... LANGFUSE_SECRET_KEY=... scripts/check_trace_completeness.py CALL_ID [--since ISO] [--names a,b]

GET only (Langfuse may be shared with other projects). A call that never escalated has no escalation.* span: pass --names for it.
"""
import argparse
import base64
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

DEFAULT = ["agent_session", "llm_request", "handoff", "turn.cost", "tool.call", "flow.transition", "escalation.move"]


def fetch(host: str, auth: str, name: str, since: str) -> list[dict]:
    q = urllib.parse.urlencode({"name": name, "fromStartTime": since, "limit": 100})
    req = urllib.request.Request(f"{host.rstrip('/')}/api/public/v2/observations?{q}", headers={"Authorization": auth})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310  (the owner's own Langfuse host)
        return json.load(r).get("data", [])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("call_id")
    ap.add_argument("--since", default=(datetime.now(timezone.utc) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    ap.add_argument("--names", default=",".join(DEFAULT))
    a = ap.parse_args()
    host, pub, sec = (os.environ.get(k, "") for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"))
    if not (host and pub and sec):
        print("LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be set", file=sys.stderr)
        return 2
    auth = "Basic " + base64.b64encode(f"{pub}:{sec}".encode()).decode()
    missing = []
    for name in a.names.split(","):
        n = sum(a.call_id in json.dumps(o) for o in fetch(host, auth, name, a.since))
        print(f"{'ok     ' if n else 'MISSING'} {name} ({n})")
        if not n:
            missing.append(name)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
