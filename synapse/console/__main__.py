"""python -m synapse.console serve [--port N] | openapi [--check]"""
import argparse
import getpass
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

from synapse import serving
from synapse.knowledge.settings import sampling_offered
from synapse.logsetup import TRACE_IDS
from synapse.providers.secrets import check_secret_env
from .answers_api import AnswersConfig
from .documents_api import DocumentsConfig
from .app import create_app, public_hosts
from .calls_api import CallsConfig
from .callstate_client import HttpCallState
from .flows_api import FlowsConfig
from . import sim_api
from .retrieval_api import RetrievalConfig
from .tools_api import ToolsConfig, load_connectors
from .transcribe_api import TranscribeConfig
from .store import init
from .throttle import Throttle
from .users import ROLES, LastSuperuser, Users

HERE = Path(__file__).parent
OPENAPI_PATH = HERE / "web" / "src" / "api" / "openapi.json"
NAV_FIXTURE_PATH = HERE / "web" / "src" / "api" / "nav-by-roles.json"
NAV_COMBOS = (("superuser",), ("admin",), ("supervisor",), ("agent",), ("admin", "supervisor"), ("agent", "supervisor"), ("admin", "agent"),
              ("flow_designer",), ("flow_designer", "supervisor"))
LOOPBACK = "127.0.0.1"
# 0.0.0.0 only because a container's published port reaches the container's own address; the host publish stays 127.0.0.1:8900.
LISTEN_HOSTS = (LOOPBACK, "0.0.0.0")


def _render() -> str:
    with tempfile.TemporaryDirectory() as d:
        logging.disable(logging.WARNING)
        try:
            schema = create_app(data_dir=Path(d), flows=FlowsConfig(root=Path(d) / "flows")).openapi()
        finally:
            logging.disable(logging.NOTSET)
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def openapi_write(path: Path = None) -> None:
    path = path or OPENAPI_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render())


def openapi_check(path: Path = None) -> bool:
    path = path or OPENAPI_PATH
    return path.is_file() and path.read_text() == _render()


def _nav_render() -> str:
    """What the UI's tests read: for each role combination (key = sorted roles joined with +) the nav and permissions /api/me returns."""
    from .authz import home, nav, permissions
    out = {"+".join(sorted(c)): {"home": home(c), "nav": nav(c), "permissions": permissions(c)} for c in NAV_COMBOS}
    return json.dumps(out, indent=2, sort_keys=True) + "\n"


def nav_fixture_write(path: Path = None) -> None:
    (path or NAV_FIXTURE_PATH).write_text(_nav_render())


def nav_fixture_check(path: Path = None) -> bool:
    path = path or NAV_FIXTURE_PATH
    return path.is_file() and path.read_text() == _nav_render()


def retrieval_config(env=os.environ) -> RetrievalConfig:
    """KNOWLEDGE_SETTINGS names the file the knowledge service reads (a volume shared with it). Unset: the routes answer 503."""
    p = env.get("KNOWLEDGE_SETTINGS")
    if not p:
        return RetrievalConfig()
    if not Path(p).parent.is_dir():
        raise SystemExit("KNOWLEDGE_SETTINGS names a file in a folder that does not exist")
    return RetrievalConfig(Path(p), sampling_offered())


def calls_config() -> CallsConfig | None:
    url = os.environ.get("CONSOLE_CALLSTATE_URL")
    return CallsConfig(client=HttpCallState(url, staff_token_file=os.environ.get("STAFF_TOKEN_FILE")), long_poll=10.0) if url else None


def sim_config(env=os.environ):
    """CONSOLE_SIM_URL names call-state's PUBLIC listener (the caller routes) and CONSOLE_SIM_ORIGIN the console's own origin, which
    call-state lists in CALL_ALLOWED_ORIGINS. https trusts the local CA and presents NO client certificate (identity stays `browser`).
    CONSOLE_SIM_CUSTOMERS lists the demo customer ids a verify may name (unset: every id is refused). Unset URL: the /api/sim routes answer 503."""
    url = env.get("CONSOLE_SIM_URL")
    if not url:
        return None
    import httpx
    from synapse.tls.clients import verify_only_context
    origin = env.get("CONSOLE_SIM_ORIGIN")
    if not origin:
        raise SystemExit("CONSOLE_SIM_ORIGIN is required with CONSOLE_SIM_URL")
    return sim_api.SimConfig(httpx.AsyncClient(base_url=url, verify=verify_only_context() if url.startswith("https") else True,
                                               timeout=httpx.Timeout(10.0, connect=2.0, read=None)), origin=origin,
                             customers=frozenset(c.strip() for c in env.get("CONSOLE_SIM_CUSTOMERS", "").split(",") if c.strip()))


def _client(url: str, total: float, connect: float, token: str | None = None):
    """An httpx client over the mutual-TLS transport for the URL (https: TLS_CLIENT_DIR), with an optional read bearer."""
    import httpx
    from synapse.tls.clients import async_transport
    return httpx.AsyncClient(base_url=url, transport=async_transport(url), timeout=httpx.Timeout(total, connect=connect),
                             **({"headers": {"Authorization": "Bearer " + token}} if token else {}))


def answers_config(env=os.environ) -> AnswersConfig:
    """CONSOLE_KNOWLEDGE_URL names the knowledge service (https gets mutual TLS as the console identity, TLS_CLIENT_DIR).
    CONSOLE_KNOWLEDGE_TOKEN_FILE is the read bearer knowledge also requires; without it the client is not built and the routes answer 503.
    CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE is the write bearer for reviews; without it the review route answers 503."""
    url, path, write_path = env.get("CONSOLE_KNOWLEDGE_URL"), env.get("CONSOLE_KNOWLEDGE_TOKEN_FILE"), env.get("CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE")
    if not url or not path:
        return AnswersConfig()
    from synapse.providers.secrets import read_secret_file

    def client(token_path: str, entry: str):
        return _client(url, 5.0, 2.0, read_secret_file(token_path, entry=entry).reveal())
    return AnswersConfig(client(path, "knowledge-read-token"), writer=client(write_path, "knowledge-write-token") if write_path else None)


def documents_config(env=os.environ) -> DocumentsConfig:
    """As answers_config, with the separate write bearer (CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE). Without it the routes answer 503."""
    url, path = env.get("CONSOLE_KNOWLEDGE_URL"), env.get("CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE")
    if not url or not path:
        return DocumentsConfig()
    from synapse.providers.secrets import read_secret_file
    return DocumentsConfig(_client(url, 45.0, 2.0, read_secret_file(path, entry="knowledge-write-token").reveal()))


def transcribe_config(env=os.environ) -> TranscribeConfig:
    """CONSOLE_STT_URL names the local Whisper's /v1 (https gets mutual TLS as the console identity, TLS_CLIENT_DIR); STT_MODEL as
    the agent worker reads it. Unset URL: builder-chat dictation answers 503."""
    url = env.get("CONSOLE_STT_URL")
    if not url:
        return TranscribeConfig()
    from synapse.knowledge.stt_prompt import stt_prompt
    from .transcribe_api import CONNECT, DEADLINE
    return TranscribeConfig(_client(url, DEADLINE, CONNECT),
                            model=env.get("STT_MODEL") or TranscribeConfig.model, server_name=env.get("CONSOLE_STT_SERVER_NAME") or None,
                            prompt=stt_prompt(env))


def mcp_client(env=os.environ):
    """CONSOLE_MCP_URL names the MCP gateway (https gets mutual TLS as the console identity, TLS_CLIENT_DIR). Unset: no MCP list."""
    if not (url := env.get("CONSOLE_MCP_URL")):
        return None
    return _client(url, 8.0, 2.0)


def studio_client(env=os.environ):
    """CONSOLE_STUDIO_URL names the studio; https gets mutual TLS under the gateway certificate (identity staff-gateway, the only
    peer the studio trusts X-Synapse-Staff from) in STUDIO_CLIENT_TLS_DIR. Unset, the console's own TLS_CLIENT_DIR is used,
    but not under SYNAPSE_REQUIRE_TLS=1: the console identity would not be trusted, so it fails closed.
    On plain http (the compose demo) CONSOLE_STUDIO_TOKEN_FILE is the gateway bearer; it is never sent over https."""
    url = env.get("CONSOLE_STUDIO_URL")
    if not url:
        return None
    import httpx
    from synapse.tls.client import AsyncRotatingTransport, ClientTls
    from synapse.tls.clients import _check, async_transport
    from synapse.tls.switch import require_tls
    folder, headers = env.get("STUDIO_CLIENT_TLS_DIR"), {}
    if folder and _check(url, env):
        transport = AsyncRotatingTransport(ClientTls(Path(folder)))
    elif require_tls(env):
        raise ValueError("STUDIO_CLIENT_TLS_DIR is required when SYNAPSE_REQUIRE_TLS=1: the studio trusts the staff role only from staff-gateway")
    else:
        transport = async_transport(url)
        if (path := env.get("CONSOLE_STUDIO_TOKEN_FILE")) and url.startswith("http://"):  # plain http only: the gateway bearer is the studio's staff-gateway identity
            from synapse.providers.secrets import read_secret_file
            headers = {"Authorization": "Bearer " + read_secret_file(path, entry="studio-gateway-token").reveal()}
    return httpx.AsyncClient(base_url=url, transport=transport, headers=headers, timeout=httpx.Timeout(10.0, connect=2.0))


class _JsonTrace(logging.Formatter):
    """The records are already JSON objects: the trace id goes in as the first key, replacing any of the record's own.
    Any other message stays as it is."""

    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        try:
            body = json.loads(msg)
        except ValueError:
            return msg
        if not isinstance(body, dict):
            return msg
        return json.dumps({"trace": record.trace_id, **{k: v for k, v in body.items() if k != "trace"}})


def configure_logging(stream=None) -> None:
    """INFO for synapse.console, one JSON line per record on stderr. The records are already JSON (ids only, no
    caller text), with the trace id added. Safe to call twice."""
    log = logging.getLogger("synapse.console")
    log.setLevel(logging.INFO)
    if not any(getattr(h, "_console", False) for h in log.handlers):
        h = logging.StreamHandler(stream or sys.stderr)
        h.setFormatter(_JsonTrace())
        h.addFilter(TRACE_IDS)
        h._console = True
        log.addHandler(h)


def run_serve(host: str = LOOPBACK, port: int = 8900) -> None:
    if host not in LISTEN_HOSTS:
        raise SystemExit("CONSOLE_LISTEN_HOST is not an allowed value: use 127.0.0.1 or 0.0.0.0")
    configure_logging()
    web_dir = Path(os.environ.get("CONSOLE_WEB_DIR", HERE / "web" / "dist"))
    insecure = os.environ.get("CONSOLE_INSECURE_LOOPBACK_COOKIES") == "1"  # plain-HTTP cookies: safe only because the host-side publish is 127.0.0.1 and the Host check holds
    from .seed import posture
    blame = posture()
    if blame:
        n = Users(init(data_dir())).demo_enabled_count()
        if n:  # demo accounts have passwords in a file: never behind a real posture
            print(f"refused to start: {n} enabled demo account(s) exist outside the demo posture (SYNAPSE_DEMO_SEED=1, "
                  f"CONSOLE_INSECURE_LOOPBACK_COOKIES=1, no TLS, not prod); check {blame}, or run seed --forget", file=sys.stderr)
            raise SystemExit(2)
    public = os.environ.get("CONSOLE_PUBLIC_ORIGINS", "")
    try:
        public_hosts(public)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    app = create_app(web_dir=web_dir, data_dir=data_dir(), insecure_loopback_cookies=insecure, public_origins=public,
                     flows=FlowsConfig(), calls=calls_config(), sim=sim_config(), port=port, studio=studio_client(),
                     bootstrap_file=os.environ.get("CONSOLE_BOOTSTRAP_FILE") or None, retrieval=retrieval_config(), answers=answers_config(), documents=documents_config(), transcribe=transcribe_config(),
                     tools=ToolsConfig(load_connectors(os.environ.get("CONSOLE_CONNECTORS_FILE") or None),
                                       Path(os.environ["TOOLS_EXPORT"]) if os.environ.get("TOOLS_EXPORT") else None,
                                       audit_chain=(Path(os.environ["TOOLS_AUDIT_DIR"]), Path(os.environ["TOOLS_AUDIT_KEY_DIR"])) if os.environ.get("TOOLS_AUDIT_DIR") and os.environ.get("TOOLS_AUDIT_KEY_DIR") else None,
                                       audit_files=(data_dir() / "audit.jsonl", Path(os.environ.get("TOOLS_AUDIT_FILE", "/var/lib/synapse/tools-audit/tools-audit.jsonl"))),
                                       mcp=mcp_client()))
    serving.serve(app, host, port)


def data_dir() -> Path:
    return Path(os.environ.get("CONSOLE_DATA_DIR", "data/console"))


def reset_password(users: Users, name: str, out: Path) -> int:
    """Owner command: a new one-time password into a 0600 file (written first), flag set, sessions ended, lockouts cleared."""
    from synapse import seedfile
    from .users import generate_password
    uid = users.find(name)
    if uid is None:
        print("no such user", file=sys.stderr)
        return 1
    pw = generate_password(name)
    if not _attempt(users, uid, "users.reset"):
        return 3
    try:
        seedfile.write_section(out, "reset", [(name, name, pw)])
    except (seedfile.SeedFileError, OSError) as e:
        _failed(users, uid, "users.reset")
        print(f"refused: {e}", file=sys.stderr)
        return 2
    try:
        users.set_password(uid, pw, must_change=True)
    except Exception as e:
        try:
            seedfile.remove_section(out, "reset")
        except (seedfile.SeedFileError, OSError):
            print(f"the one-time password in {out} is NOT in effect: delete it", file=sys.stderr)
        _failed(users, uid, "users.reset")
        print(f"reset stopped: {type(e).__name__}; the old password still applies", file=sys.stderr)
        return 3
    try:
        Throttle(users.path, time.time).unlock(uid)
    except Exception as e:
        try:  # the password did change: a failure row would say it did not
            _row(users, uid, "users.reset", "partial", "password_reset")
        except Exception as e2:
            print(f"the partial audit row was not written either: {type(e2).__name__}", file=sys.stderr)
        print(f"reset stopped: {type(e).__name__}; the password WAS changed (the one-time password in {out} is in effect) but the lockouts were not cleared", file=sys.stderr)
        return 3
    print(f"one-time password file: {out}")
    return _audit(users, uid, "users.reset", "password_reset")


def _row(users: Users, uid: int | None, action: str, outcome: str, reason: str) -> None:
    from .audit import JsonlAudit
    res = "user" if uid is None else f"user:{users.get_any(uid).staff_id}"
    JsonlAudit(data_dir() / "audit.jsonl", time.time).write("cli", action, res, outcome, reason=reason)


def _attempt(users: Users, uid: int | None, action: str) -> bool:
    """The attempt row, written before the change (as the API routes do). False, with a message, when it cannot be: the caller then changes nothing."""
    try:
        _row(users, uid, action, "attempt", "ok")
    except Exception as e:
        print(f"refused: the audit row could not be written ({type(e).__name__}); nothing was changed", file=sys.stderr)
        return False
    return True


def _failed(users: Users, uid: int | None, action: str) -> None:
    """The outcome row when the change itself raised: a closed reason code, never the exception's text."""
    try:
        _row(users, uid, action, "failure", "change_failed")
    except Exception as e:
        print(f"the failure audit row was not written either: {type(e).__name__}", file=sys.stderr)


def _stopped(e: Exception) -> int:
    print(f"stopped: {type(e).__name__}; see the audit log", file=sys.stderr)  # the type only: the text may hold a secret
    return 3


def _audit(users: Users, uid: int, action: str, reason: str) -> int:
    """The outcome row after a host-level change (actor "cli", no secrets). 0, or 3 when the row could not be written."""
    try:
        _row(users, uid, action, "success", reason)
    except Exception as e:
        print(f"the change is made but the audit row failed: {type(e).__name__}", file=sys.stderr)
        return 3
    return 0


def run_users(a) -> int:
    users = Users(init(data_dir()))
    if a.users_cmd == "list":
        demo = {n for _, n, _ in users.demo_accounts()}
        for name, role, disabled in users.list():
            print(f"{name}\t{role}{'\tdisabled' if disabled else ''}{'\tdemo' if name in demo else ''}")
        return 0
    if a.users_cmd == "unlock":
        uid = users.find(a.name)
        if uid is None:
            print("no such user", file=sys.stderr)
            return 1
        if not _attempt(users, uid, "users.unlock"):
            return 3
        try:
            Throttle(users.path, time.time).unlock(uid)
        except Exception as e:
            _failed(users, uid, "users.unlock")
            return _stopped(e)
        print("unlocked")
        return _audit(users, uid, "users.unlock", "ok")
    if a.users_cmd == "reset-password":
        return reset_password(users, a.name, Path(a.out))
    if a.users_cmd == "disable":
        uid = users.find(a.name)
        if uid is None:
            print("no such user", file=sys.stderr)
            return 1
        if not _attempt(users, uid, "users.disable"):
            return 3
        try:
            users.disable(a.name)
        except LastSuperuser:
            try:
                _row(users, uid, "users.disable", "refused", "last_superuser")
            except Exception as e:
                print(f"the refusal audit row was not written: {type(e).__name__}", file=sys.stderr)
            print("refused: the last active superuser cannot be disabled", file=sys.stderr)
            return 1
        except Exception as e:
            _failed(users, uid, "users.disable")
            return _stopped(e)
        print("disabled")
        return _audit(users, uid, "users.disable", "user_disabled")
    if a.users_cmd == "add":
        if not sys.stdin.isatty():
            print("a password can only be typed at a terminal", file=sys.stderr)
            return 1
        first, again = getpass.getpass("Password: "), getpass.getpass("Password again: ")
        if first != again:
            print("the passwords differ", file=sys.stderr)
            return 1
        if not _attempt(users, None, "users.create"):
            return 3
        try:
            roles = [x.strip() for x in a.roles.split(",")] if a.roles else None
            u = users.add_user(a.name, first, a.role or (roles or [""])[0], roles=roles)
        except ValueError as e:
            _failed(users, None, "users.create")
            print(str(e), file=sys.stderr)
            return 1
        except Exception as e:
            _failed(users, None, "users.create")
            return _stopped(e)
        print("user added")
        return _audit(users, u.id, "users.create", "user_created")
    return 2  # argparse admits no other command


def main(argv: list[str]) -> int:
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    ap = argparse.ArgumentParser(prog="synapse.console")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8900)
    o = sub.add_parser("openapi")
    o.add_argument("--check", action="store_true")
    sd = sub.add_parser("seed")
    sd.add_argument("--out", help="the roster file (default .secrets/demo/demo-roster.md)")
    sd.add_argument("--rotate", "--reset-passwords", dest="reset_passwords", action="store_true")
    sd.add_argument("--forget", action="store_true")
    u = sub.add_parser("users").add_subparsers(dest="users_cmd", required=True)
    add = u.add_parser("add")
    add.add_argument("name")
    g = add.add_mutually_exclusive_group(required=True)
    g.add_argument("--role", choices=ROLES)
    g.add_argument("--roles", help="comma list, e.g. admin,supervisor")
    u.add_parser("reset-password").add_argument("name")
    u.choices["reset-password"].add_argument("--out", required=True)
    u.add_parser("list")
    u.add_parser("disable").add_argument("name")
    u.add_parser("unlock").add_argument("name")
    nf = sub.add_parser("nav-fixture")
    nf.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "nav-fixture":
        if not a.check:
            nav_fixture_write()
        elif not nav_fixture_check():
            print("nav-by-roles.json is stale: run python -m synapse.console nav-fixture", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "seed":
        from . import seed
        return seed.run(a.out, reset=a.reset_passwords, forget=a.forget, data_dir=data_dir())
    if a.cmd == "users":
        return run_users(a)
    if a.cmd == "serve":
        run_serve(host=os.environ.get("CONSOLE_LISTEN_HOST", LOOPBACK), port=a.port)
    elif a.cmd == "openapi" and a.check:
        if not openapi_check():
            print("openapi.json is stale: run python -m synapse.console openapi", file=sys.stderr)
            return 1
    elif a.cmd == "openapi":
        openapi_write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
