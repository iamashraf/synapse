import os
from pathlib import Path

from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls

from .app import create_app


def build_listeners(env=os.environ) -> list[Listener]:
    """Browser (no client certificate) and internal (mTLS) listeners; empty while the stack is still plain http."""
    folder = switch.server_folder(env, calls_services=False)
    # it dispatches to LiveKit: an https LiveKit (or the switch) needs the client folder even before the listeners exist
    if (env.get("LIVEKIT_URL", "").startswith("https://") or switch.require_tls(env)) and not env.get("TLS_CLIENT_DIR"):
        raise ValueError("TLS_CLIENT_DIR is required for call-state's LiveKit hop")
    if folder is None:
        return []
    host = env.get("CALLSTATE_HOST", "127.0.0.1")
    return [Listener("browser", host, int(env.get("CALLSTATE_PORT", "8800")), folder, False, anonymous="browser"),
            Listener("internal", host, int(env.get("CALLSTATE_INTERNAL_PORT", "8803")), folder, True)]


def policy_for(app) -> dict:
    """The shared table, minus a MOUNT entry for a mount this app does not have (no SDK_DIST) and the test-posture route when absent."""
    mounts = {f"MOUNT {r.path or '/'}" for r in app.routes if type(r).__name__ == "Mount"}
    posture = "POST /test/reset_bank" in app.state.routes
    return {k: v for k, v in policies.CALLSTATE.items()
            if (not k.startswith("MOUNT ") or k in mounts) and (k != "POST /test/reset_bank" or posture)}


def own_audit_dir(env=os.environ) -> None:
    """Each service writes its own audit directory: the chain refuses a second writer, so call-state takes $AUDIT_DIR/callstate."""
    if env.get("AUDIT_DIR"):
        env["AUDIT_DIR"] = str(Path(env["AUDIT_DIR"]) / "callstate")


def main() -> None:
    own_audit_dir()
    listeners = build_listeners()
    app = create_app()
    if listeners:
        serve_tls(app, listeners, policy_for(app))
    else:
        # shortcut: plain HTTP and loopback by default until SYNAPSE_REQUIRE_TLS=1 at the cutover; a container sets CALLSTATE_HOST, publish it on 127.0.0.1 only
        serve(app, host=os.environ.get("CALLSTATE_HOST", "127.0.0.1"), port=int(os.environ.get("CALLSTATE_PORT", "8800")))


if __name__ == "__main__":
    main()
