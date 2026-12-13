import logging
import os
import sys
from pathlib import Path

from synapse.envcfg import env_setting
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


def make_app(strict_identity: bool = False):
    """The date-of-birth step is on when DOB_PEPPER_FILE names the pepper file (mode 600, at least 32 characters; never
    an environment value). A bad file stops the start. With no file configured the service starts with the
    date-of-birth step off: /dob refuses, so no caller can reach strong_verified by voice (the voice match itself is
    unchanged and reaches no bank action)."""
    path = os.environ.get("DOB_PEPPER_FILE")
    if not path:
        return create_app(strict_identity=strict_identity)
    try:
        pepper = read_secret_file(path, entry="DOB_PEPPER_FILE").reveal()
    except SecretFileError as e:
        raise SystemExit(f"DOB_PEPPER_FILE is unusable: {e.why}") from None  # the reason, never the content
    if len(pepper) < MIN_PEPPER:
        raise SystemExit(f"DOB_PEPPER_FILE must hold at least {MIN_PEPPER} characters")
    return create_app(dob_pepper=pepper, strict_identity=strict_identity)


def _demo_seed(name):
    def load():
        from . import demo_seed
        return getattr(demo_seed, name)
    return load


def _remove_customer():
    from .demo_remove import main
    return main


def _copy_to_postgres():
    from .pg_copy import main
    return main


# one-shot commands (they import lazily): seed-bank, seed-callers, the reseed's steps, operator-only removal, the cutover's copy (call-state stopped)
ONE_SHOTS = {"seed-bank": _demo_seed("bank_main"), "seed-callers": _demo_seed("main"), "add-customer": _demo_seed("add_main"), "remove-customer": _remove_customer,
             "wipe-store": _demo_seed("wipe_main"), "demo-counts": _demo_seed("counts_main"), "bank-count": _demo_seed("bank_count_main"),
             "copy-to-postgres": _copy_to_postgres, "grant-consent": _demo_seed("consent_main")}


def main(argv: list[str] | None = None) -> int | None:
    argv = argv or []
    if argv and argv[0] in ONE_SHOTS:  # a one-shot command never starts the server
        return ONE_SHOTS[argv[0]]()(argv[1:])
    if argv:  # a typo or --help must not start the server (and seed an empty bank)
        print("usage: python -m synapse.callstate [seed-bank --out FILE [--db STATE_DB] [--data customers.json]"
              " | seed-callers --out FILE [--db STATE_DB] [--data callers.json] [--reset [--all] | --add]"
              " | add-customer --name NAME --out FILE [--db STATE_DB]"
              " | remove-customer --id ID --out FILE [--db STATE_DB]"
              " | grant-consent --store FILE --key FILE [--db STATE_DB]"
              " | wipe-store [--db STATE_DB] | demo-counts [--db STATE_DB] | bank-count [--db STATE_DB]"
              " | copy-to-postgres --from SQLITE_FILE]", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO)
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    own_audit_dir()
    listeners = build_listeners()
    app = make_app(strict_identity=bool(listeners))  # TLS listeners: the peer's certificate names the service; plain HTTP stays lenient
    if listeners:
        serve_tls(app, listeners, policy_for(app))
    else:
        # shortcut: plain HTTP and loopback by default until SYNAPSE_REQUIRE_TLS=1 at the cutover; a container sets CALLSTATE_HOST, publish it on 127.0.0.1 only
        serve(app, host=os.environ.get("CALLSTATE_HOST", "127.0.0.1"), port=env_setting("CALLSTATE_PORT", "8800", int, 1, 65535))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
