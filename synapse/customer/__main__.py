"""python -m synapse.customer serve [--port N]: env CUSTOMER_CALLSTATE_URL, CUSTOMER_ORIGIN, CUSTOMER_WEB_DIR, CUSTOMER_DATA_DIR,
CUSTOMER_INSECURE_LOOPBACK_COOKIES=1 (demo, plain HTTP), CUSTOMER_DEMO_PHONE=1 (off by default),
CUSTOMER_PEER_TOKEN_FILE (the secret shared with call-state for its per-peer caps; unset: none sent)."""
import argparse
import logging
import os
from pathlib import Path

import httpx

from synapse import serving
from synapse.providers.secrets import read_secret_file
from .app import create_app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("serve")
    ap.add_argument("--port", type=int, default=8901)
    port = ap.parse_args().port
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines carry the upstream path (the call id)
    data = Path(os.environ.get("CUSTOMER_DATA_DIR", "data/customer"))
    data.mkdir(parents=True, exist_ok=True)
    peer_file = os.environ.get("CUSTOMER_PEER_TOKEN_FILE")  # a bad file stops startup, never a silent per-gateway cap
    peer_token = read_secret_file(peer_file, entry="CUSTOMER_PEER_TOKEN_FILE").reveal() if peer_file else None
    app = create_app(
        upstream=httpx.AsyncClient(base_url=os.environ.get("CUSTOMER_CALLSTATE_URL", "http://callstate:8800"),
                                   timeout=httpx.Timeout(10.0, connect=2.0, read=None)),  # read=None: the event stream is long-lived
        origin=os.environ.get("CUSTOMER_ORIGIN", f"http://help.localhost:{port}"),
        web_dir=Path(os.environ.get("CUSTOMER_WEB_DIR", "web")),
        insecure_loopback_cookies=os.environ.get("CUSTOMER_INSECURE_LOOPBACK_COOKIES") == "1",
        demo_phone=os.environ.get("CUSTOMER_DEMO_PHONE") == "1", feedback_file=data / "feedback.jsonl", peer_token=peer_token)
    serving.serve(app, os.environ.get("CUSTOMER_LISTEN_HOST", "127.0.0.1"), port)


if __name__ == "__main__":
    main()
