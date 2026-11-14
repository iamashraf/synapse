"""The console gateway for the preflight: run_serve's wiring, but writing a temp copy of flows/ (never the repo's), run by scripts/preflight.py.
Env: GATEWAY_PORT, FLOWS_ROOT, CONSOLE_DATA_DIR, CONSOLE_WEB_DIR, CONSOLE_CALLSTATE_URL, STAFF_TOKEN_FILE, CONSOLE_INSECURE_LOOPBACK_COOKIES."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse import serving  # noqa: E402
from synapse.console.__main__ import HERE, calls_config, data_dir  # noqa: E402
from synapse.console.app import create_app  # noqa: E402
from synapse.console.flows_api import FlowsConfig  # noqa: E402

if __name__ == "__main__":
    port = int(os.environ["GATEWAY_PORT"])
    web_dir = Path(os.environ.get("CONSOLE_WEB_DIR", HERE / "web" / "dist"))
    insecure = os.environ.get("CONSOLE_INSECURE_LOOPBACK_COOKIES") == "1"
    app = create_app(web_dir=web_dir, data_dir=data_dir(), insecure_loopback_cookies=insecure,
                     flows=FlowsConfig(root=Path(os.environ["FLOWS_ROOT"])), calls=calls_config(), port=port)
    serving.serve(app, "127.0.0.1", port)
