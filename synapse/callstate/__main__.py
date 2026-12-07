import logging
import os
import sys
from pathlib import Path

from synapse.providers.secrets import SecretFileError, check_secret_env, read_secret_file
from synapse.serving import serve
from synapse.tls import switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls

from .app import create_app, policy_for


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


def own_audit_dir(env=os.environ) -> None:
    """Each service writes its own audit directory: the chain refuses a second writer, so call-state takes $AUDIT_DIR/callstate."""
    if env.get("AUDIT_DIR"):
        env["AUDIT_DIR"] = str(Path(env["AUDIT_DIR"]) / "callstate")

MIN_PEPPER = 32  # characters


def make_app():
    """The date-of-birth step is on when DOB_PEPPER_FILE names the pepper file (mode 600, at least 32 characters; never
    an environment value). A bad file stops the start. With no file configured the service starts with the
    date-of-birth step off: /dob refuses, so no caller can reach strong_verified by voice (the voice match itself is
    unchanged and reaches no bank action)."""
    path = os.environ.get("DOB_PEPPER_FILE")
    if not path:
        return create_app()
    try:
        pepper = read_secret_file(path, entry="DOB_PEPPER_FILE").reveal()
    except SecretFileError as e:
        raise SystemExit(f"DOB_PEPPER_FILE is unusable: {e.why}") from None  # the reason, never the content
    if len(pepper) < MIN_PEPPER:
        raise SystemExit(f"DOB_PEPPER_FILE must hold at least {MIN_PEPPER} characters")
    return create_app(dob_pepper=pepper)


def main(argv: list[str] | None = None) -> int | None:
    argv = argv or []
    if argv and argv[0] == "seed-callers":  # a one-shot command: it never starts the server
        from .demo_seed import main as seed_main
        return seed_main(argv[1:])
    if argv and argv[0] == "add-customer":  # one-shot, the same gates and insert as seed-callers
        from .demo_seed import add_main
        return add_main(argv[1:])
    if argv and argv[0] == "remove-customer":  # one-shot, operator only: there is no HTTP route
        from .demo_remove import main as remove_main
        return remove_main(argv[1:])
    if argv and argv[0] == "wipe-store":  # one-shot, the demo wipe on Postgres (call-state stopped)
        from .demo_seed import wipe_main
        return wipe_main(argv[1:])
    if argv and argv[0] == "demo-counts":  # one-shot, read only: the reseed's verify step
        from .demo_seed import counts_main
        return counts_main(argv[1:])
    if argv and argv[0] == "copy-to-postgres":  # one-shot, the cutover's copy of customers and callers (call-state stopped)
        from .pg_copy import main as copy_main
        return copy_main(argv[1:])
    if argv and argv[0] == "grant-consent":  # one-shot, the reseed's consent grant (scripts/demo_reseed.sh)
        from .demo_seed import consent_main
        return consent_main(argv[1:])
    if argv:  # a typo or --help must not start the server (and seed an empty bank)
        print("usage: python -m synapse.callstate [seed-callers --out FILE [--db STATE_DB] [--reset [--all] | --add]"
              " | add-customer --name NAME --out FILE [--db STATE_DB]"
              " | remove-customer --id ID --out FILE [--db STATE_DB]"
              " | grant-consent --store FILE --key FILE [--db STATE_DB]"
              " | copy-to-postgres --from SQLITE_FILE]", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO)
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    own_audit_dir()
    listeners = build_listeners()
    app = make_app()
    if listeners:
        serve_tls(app, listeners, policy_for(app))
    else:
        # shortcut: plain HTTP and loopback by default until SYNAPSE_REQUIRE_TLS=1 at the cutover; a container sets CALLSTATE_HOST, publish it on 127.0.0.1 only
        serve(app, host=os.environ.get("CALLSTATE_HOST", "127.0.0.1"), port=int(os.environ.get("CALLSTATE_PORT", "8800")))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
