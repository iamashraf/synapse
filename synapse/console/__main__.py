"""python -m synapse.console serve [--port N] | openapi [--check]"""
import argparse
import getpass
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from synapse import serving
from .app import create_app
from .calls_api import CallsConfig
from .callstate_client import HttpCallState
from .flows_api import FlowsConfig
from .store import init
from .throttle import Throttle
from .users import ROLES, Users

HERE = Path(__file__).parent
OPENAPI_PATH = HERE / "web" / "src" / "api" / "openapi.json"
LOOPBACK = "127.0.0.1"
# 0.0.0.0 exists only because a container's published port reaches the container's own address. The host side of
# the publish stays 127.0.0.1:8900 (compose); the exact-Host and Origin checks still refuse any other name.
LISTEN_HOSTS = (LOOPBACK, "0.0.0.0")


def _render() -> str:
    with tempfile.TemporaryDirectory() as d:  # the staff routes only mount with a data dir
        schema = create_app(data_dir=Path(d), flows=FlowsConfig(root=Path(d) / "flows")).openapi()
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def openapi_write(path: Path = None) -> None:
    path = path or OPENAPI_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render())


def openapi_check(path: Path = None) -> bool:
    path = path or OPENAPI_PATH
    return path.is_file() and path.read_text() == _render()


def calls_config() -> CallsConfig | None:
    url = os.environ.get("CONSOLE_CALLSTATE_URL")
    return CallsConfig(client=HttpCallState(url, staff_token_file=os.environ.get("STAFF_TOKEN_FILE"))) if url else None


def run_serve(host: str = LOOPBACK, port: int = 8900) -> None:
    if host not in LISTEN_HOSTS:
        raise SystemExit("CONSOLE_LISTEN_HOST is not an allowed value: use 127.0.0.1 or 0.0.0.0")
    web_dir = Path(os.environ.get("CONSOLE_WEB_DIR", HERE / "web" / "dist"))
    insecure = os.environ.get("CONSOLE_INSECURE_LOOPBACK_COOKIES") == "1"  # plain-HTTP cookies: safe only because the host-side publish is 127.0.0.1 and the Host check holds
    app = create_app(web_dir=web_dir, data_dir=data_dir(), insecure_loopback_cookies=insecure,
                     flows=FlowsConfig(), calls=calls_config(), port=port)
    serving.serve(app, host, port)


def data_dir() -> Path:
    return Path(os.environ.get("CONSOLE_DATA_DIR", "data/console"))


def run_users(a) -> int:
    users = Users(init(data_dir()))
    if a.users_cmd == "list":
        for name, role, disabled in users.list():
            print(f"{name}\t{role}{'\tdisabled' if disabled else ''}")
        return 0
    if a.users_cmd == "unlock":
        uid = users.find(a.name)
        if uid is None:
            print("no such user", file=sys.stderr)
            return 1
        Throttle(users.path, time.time).unlock(uid)
        print("unlocked")
        return 0
    if a.users_cmd == "disable":
        ok = users.disable(a.name)
        print("disabled" if ok else "no such user", file=sys.stderr if not ok else sys.stdout)
        return 0 if ok else 1
    if not sys.stdin.isatty():
        print("a password can only be typed at a terminal", file=sys.stderr)
        return 1
    first, again = getpass.getpass("Password: "), getpass.getpass("Password again: ")
    if first != again:
        print("the passwords differ", file=sys.stderr)
        return 1
    try:
        users.add_user(a.name, first, a.role)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    print("user added")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="synapse.console")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8900)
    o = sub.add_parser("openapi")
    o.add_argument("--check", action="store_true")
    sd = sub.add_parser("seed")
    sd.add_argument("--out", required=True)
    sd.add_argument("--reset-passwords", action="store_true")
    sd.add_argument("--forget", action="store_true")
    u = sub.add_parser("users").add_subparsers(dest="users_cmd", required=True)
    add = u.add_parser("add")
    add.add_argument("name")
    add.add_argument("--role", required=True, choices=ROLES)
    u.add_parser("list")
    u.add_parser("disable").add_argument("name")
    u.add_parser("unlock").add_argument("name")
    a = ap.parse_args(argv)
    if a.cmd == "seed":
        from . import seed
        return seed.run(Path(a.out), reset=a.reset_passwords, forget=a.forget, data_dir=data_dir())
    if a.cmd == "users":
        return run_users(a)
    if a.cmd == "serve":
        run_serve(host=os.environ.get("CONSOLE_LISTEN_HOST", LOOPBACK), port=a.port)
    elif a.check:
        if not openapi_check():
            print("openapi.json is stale: run python -m synapse.console openapi", file=sys.stderr)
            return 1
    else:
        openapi_write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
