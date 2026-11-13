"""python -m synapse.console serve [--port N] | openapi [--check]"""
import argparse
import json
import os
import sys
from pathlib import Path

from synapse import serving
from .app import create_app

HERE = Path(__file__).parent
OPENAPI_PATH = HERE / "web" / "src" / "api" / "openapi.json"
LOOPBACK = "127.0.0.1"


def _render() -> str:
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def openapi_write(path: Path = None) -> None:
    path = path or OPENAPI_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render())


def openapi_check(path: Path = None) -> bool:
    path = path or OPENAPI_PATH
    return path.is_file() and path.read_text() == _render()


def run_serve(host: str = LOOPBACK, port: int = 8900) -> None:
    if host != LOOPBACK:
        raise SystemExit(f"the console binds {LOOPBACK} only, not {host!r}")
    web_dir = Path(os.environ.get("CONSOLE_WEB_DIR", HERE / "web" / "dist"))
    serving.serve(create_app(web_dir=web_dir), host, port)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="synapse.console")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8900)
    o = sub.add_parser("openapi")
    o.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        run_serve(port=a.port)
    elif a.check:
        if not openapi_check():
            print("openapi.json is stale: run python -m synapse.console openapi", file=sys.stderr)
            return 1
    else:
        openapi_write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
