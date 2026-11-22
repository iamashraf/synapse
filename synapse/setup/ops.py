"""Thin wrappers over stack.sh, pki.py and the console's users command. Never prints or captures a password."""
import os
import subprocess

from synapse.setup.ctx import Ctx, RunResult

CONSOLE = "synapse-console-1"


def add_parser(sub) -> None:
    sub.add_parser("status", help="stack and certificate status").set_defaults(run=run_status)
    p = sub.add_parser("seed", help="seed demo data")
    s = p.add_subparsers(dest="what", metavar="WHAT", required=True)
    d = s.add_parser("demo", help="seed the demo accounts (STACK_DEMO=1 scripts/stack.sh seed)")
    d.add_argument("--rotate", action="store_true", help="rotate the demo passwords")
    d.set_defaults(run=run_seed)
    u = sub.add_parser("user", help="manage console users").add_subparsers(dest="what", metavar="ACTION", required=True)
    a = u.add_parser("add", help="add a console user; the console prompts for the password")
    a.add_argument("name")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--role")
    g.add_argument("--roles", help="comma list, e.g. admin,supervisor")
    a.set_defaults(run=run_user_add)


def _run(ctx: Ctx, argv: list[str], what: str, **kw) -> RunResult:
    try:
        return ctx.run(argv, **kw)
    except subprocess.TimeoutExpired:
        return RunResult(1, f"{what} timed out\n")
    except OSError as e:  # podman, sh or the venv python is missing
        return RunResult(1, f"{what} could not run: {e.strerror or type(e).__name__}\n")


def _show(ctx: Ctx, r: RunResult) -> None:
    if r.stdout.strip():
        print(r.stdout.rstrip(), file=ctx.out if r.rc == 0 else ctx.err)


def _stack(ctx: Ctx, *args: str) -> list[str]:
    return ["sh", str(ctx.paths.root / "scripts/stack.sh"), *args]


def run_status(args, ctx: Ctx) -> int:
    r = _run(ctx, _stack(ctx, "status"), "stack.sh status", env=dict(os.environ))
    _show(ctx, r)
    rc = r.rc
    if not ctx.paths.pki_dir.is_dir():
        print(f"no PKI at {ctx.paths.pki_dir}; run synapse init", file=ctx.out)
        return rc
    root = ctx.paths.root
    p = _run(ctx, [str(root / ".venv/bin/python"), str(root / "scripts/pki.py"), "status"], "pki.py status",
             env={**os.environ, "SYNAPSE_PKI_DIR": str(ctx.paths.pki_dir)})
    _show(ctx, p)
    return rc or p.rc


def run_seed(args, ctx: Ctx) -> int:
    r = _run(ctx, _stack(ctx, "seed", *(["--rotate"] if args.rotate else [])), "stack.sh seed", env={**os.environ, "STACK_DEMO": "1"})
    _show(ctx, r)  # stack.sh already withholds the credentials
    return r.rc


def run_user_add(args, ctx: Ctx) -> int:
    from synapse.console.users import ROLES
    name = args.name
    got = [args.role] if args.role is not None else args.roles.split(",")
    if not name.strip() or len(name) > 64 or name.startswith("-"):
        print("the name must be 1 to 64 characters and not start with -", file=ctx.err)
        return 2
    if any(x not in ROLES for x in got):
        print(f"the role must be one of {', '.join(ROLES)}", file=ctx.err)
        return 2
    r = _run(ctx, ["podman", "inspect", "-f", "{{.State.Running}}", CONSOLE], "podman")
    if r.rc != 0 or r.stdout.strip() != "true":
        print("console container is not running; start the stack first" + (f" ({r.stdout.strip()})" if r.stdout.strip() not in ("", "false") else ""), file=ctx.err)
        return 1
    flag = ["--role", args.role] if args.role is not None else ["--roles", args.roles]
    return _run(ctx, ["podman", "exec", "-it", CONSOLE, "python", "-m", "synapse.console", "users", "add", name, *flag], "podman exec", tty=True).rc
