"""python -m synapse.customer serve [--port N]: env CUSTOMER_CALLSTATE_URL, CUSTOMER_ORIGIN, CUSTOMER_WEB_DIR, CUSTOMER_DATA_DIR,
CUSTOMER_INSECURE_LOOPBACK_COOKIES=1 (demo, plain HTTP), CUSTOMER_DEMO_PHONE=1 (off by default)."""
import argparse
import logging
import os
from pathlib import Path

import httpx

from synapse import serving
from .app import create_app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("serve")
    ap.add_argument("--port", type=int, default=8901)
    port = ap.parse_args().port
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines carry the upstream path (the call id)
    data = Path(os.environ.get("CUSTOMER_DATA_DIR", "data/customer"))
    data.mkdir(parents=True, exist_ok=True)
    app = create_app(
        upstream=httpx.AsyncClient(base_url=os.environ.get("CUSTOMER_CALLSTATE_URL", "http://callstate:8800"),
                                   timeout=httpx.Timeout(10.0, connect=2.0, read=None)),  # read=None: the event stream is long-lived
        origin=os.environ.get("CUSTOMER_ORIGIN", f"http://help.localhost:{port}"),
        web_dir=Path(os.environ.get("CUSTOMER_WEB_DIR", "web")),
        insecure_loopback_cookies=os.environ.get("CUSTOMER_INSECURE_LOOPBACK_COOKIES") == "1",
        demo_phone=os.environ.get("CUSTOMER_DEMO_PHONE") == "1", feedback_file=data / "feedback.jsonl")
    serving.serve(app, os.environ.get("CUSTOMER_LISTEN_HOST", "127.0.0.1"), port)


if __name__ == "__main__":
    main()
