"""Call-state for the preflight: the real app with a fake dispatcher (no LiveKit), run by scripts/preflight.py.
Env: STATE_DB, AUDIT_LOG, HANDOFF_FILE, CALLSTATE_PORT, LIVEKIT_API_KEY/SECRET (fakes), FLOWS_ROOT (optional)."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.callstate.app import create_app  # noqa: E402
from synapse.serving import serve  # noqa: E402
from synapse.studio.load_agent import seed_snapshot  # noqa: E402


class FakeDispatcher:
    """Records each dispatch and writes its metadata (call id, worker token) to a 0600 file for the preflight to read."""

    def __init__(self, handoff: Path):
        self.handoff, self.calls = Path(handoff), []

    def dispatch(self, agent_name, room, metadata):
        self.calls.append((agent_name, room, metadata))
        fd = os.open(self.handoff, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(json.loads(metadata), f)
        os.chmod(self.handoff, 0o600)


if __name__ == "__main__":
    flows = os.environ.get("FLOWS_ROOT")
    app = create_app(dispatcher=FakeDispatcher(os.environ["HANDOFF_FILE"]), state_db=os.environ["STATE_DB"],
                     audit_path=os.environ["AUDIT_LOG"], flows_root=Path(flows) if flows else None,
                     studio_snapshot=None if os.environ.get("STUDIO_PUBLISHED") else seed_snapshot())
    serve(app, host="127.0.0.1", port=int(os.environ["CALLSTATE_PORT"]))
