"""Create what is missing, never overwrite. Prints class names and paths; never a value."""
import os
import re

from scripts.pki import folders
from synapse.pki.leafhours import validate_hours, write_leaf_hours
from synapse.setup.ctx import Ctx
from synapse.setup.doctor import _env_values
from synapse.setup.paths import Paths
from synapse.setup.registry import REGISTRY

HINT = "podman is not answering; start the podman machine, then re-run init"
_TRACKED = [c for c in REGISTRY if c.kind != "external" and not c.optional]  # test-reset-token only exists for up --test


def present(paths: Paths) -> set[str]:
    env = _env_values_from(paths)
    out = set()
    for c in _TRACKED:
        p = paths.root / c.location
        if c.kind == "file":
            ok = p.is_file()
        elif c.kind == "env":
            ok = all(env.get(k) for k in c.location.split(","))
        elif c.kind == "audit":
            ok = p.is_dir() and any(p.glob("*.key"))
        elif c.name == "ca":
            ok = (paths.pki_dir / "ca/ca.key").is_file()
        else:  # leaf
            ok = all((paths.pki_dir / "live" / f / "tls.crt").is_file() for f, _, _ in folders())
        if ok:
            out.add(c.name)
    return out


def _env_values_from(paths: Paths) -> dict[str, str]:
    return _env_values(type("C", (), {"paths": paths})())  # doctor's parser only reads ctx.paths


def add_parser(sub) -> None:
    p = sub.add_parser("init", help="create missing secrets and certificates; never overwrites")
    p.add_argument("--dry-run", action="store_true", help="list what would be created; run nothing")
    p.add_argument("--leaf-hours", type=int, help="certificate lifetime in hours (9 to 720), saved for later renewals")
    p.set_defaults(run=run)


def _names(names) -> str:
    return ", ".join(c.name for c in _TRACKED if c.name in names)


def _paths(ctx: Ctx, names) -> None:
    for c in _TRACKED:
        if c.name in names:
            loc = ctx.paths.pki_dir if c.kind == "pki" else c.location
            print(f"  {c.name}: {loc}", file=ctx.out)


def _report(ctx: Ctx, before: set[str]) -> None:
    now = present(ctx.paths)
    for label, names in (("created", now - before), ("kept", before & now)):
        if names:
            print(f"{label}: {_names(names)}", file=ctx.out)
            _paths(ctx, names)


def run(args, ctx: Ctx) -> int:
    if args.leaf_hours is not None:
        try:
            validate_hours(str(args.leaf_hours))
        except ValueError as e:
            print(str(e), file=ctx.err)
            return 2
    before = present(ctx.paths)
    if args.dry_run:
        missing = {c.name for c in _TRACKED} - before
        print(f"would create: {_names(missing) or 'nothing'}", file=ctx.out)
        print(f"exists: {_names(before) or 'nothing'}", file=ctx.out)
        _paths(ctx, missing | before)
        return 0
    root = ctx.paths.root
    pki = [str(root / ".venv/bin/python"), str(root / "scripts/pki.py")]
    env = {**os.environ, "SYNAPSE_PKI_DIR": str(ctx.paths.pki_dir)}
    steps = (
        (["sh", str(root / "scripts/stack.sh"), "ensure-secrets"], None),
        ([*pki, "init", "--if-absent"], env),
        ([*pki, "renew"], env),
    )
    for argv, e in steps:
        step = " ".join(argv[-2:])
        try:
            r = ctx.run(argv, env=e) if e else ctx.run(argv)
        except OSError as ex:
            print(f"init stopped at {step}: {ex.strerror or type(ex).__name__}", file=ctx.err)
            _report(ctx, before)
            return 1
        if r.rc != 0:
            if r.stdout.strip():
                print(r.stdout.rstrip(), file=ctx.err)
            down = argv[-1] == "ensure-secrets" and not _podman_ok(ctx)
            if down:
                print(HINT, file=ctx.err)
            _report(ctx, before)
            if r.rc == 3 and not down:  # with podman down stack.sh assumes volumes exist, so a "refusal" would be false
                m = re.search(r"^(\w+) is missing or empty", r.stdout, re.M)
                print(f"init refused: {m.group(1) if m else 'a value that cannot be generated'}; nothing was changed", file=ctx.err)
                return 3
            print(f"init stopped at {step}; fix the cause and re-run init", file=ctx.err)
            return 1
        if argv[-1] == "ensure-secrets" and args.leaf_hours is not None:  # after a refusal check, before leaves are issued
            write_leaf_hours(ctx.paths.pki_dir, args.leaf_hours)
            print(f"leaf hours {args.leaf_hours}: {ctx.paths.pki_dir / 'leaf_hours'}", file=ctx.out)
    _report(ctx, before)
    return 0


def _podman_ok(ctx: Ctx) -> bool:
    try:
        return ctx.run(["podman", "volume", "ls"]).rc == 0
    except OSError:  # podman is not installed
        return False
