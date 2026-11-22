"""Rotate one secret class. Prints class names and paths; never a value. Without --yes it only prints the plan."""
import os
import secrets
from datetime import timedelta

from synapse.pki.leafhours import validate_hours, write_leaf_hours
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import CA_ROLL_BEFORE
from synapse.setup.ctx import Ctx, RunResult
from synapse.setup.paths import Paths
from synapse.setup.registry import REGISTRY, SecretClass, by_name

OVERLAYS = ("STACK_DEMO", "STACK_MTLS", "STUDIO_USE_ANT_LOGIN")
PY_SERVICES = "callstate console memory knowledge observer tts livekit-tls studio studio-assistant agent"  # services that mount live leaves
CUSTOMER = "customer"  # demo+mtls only: file-mounts the CA, so a CA rotation needs a recreate


def new_value(cls: SecretClass, key: str | None = None) -> str:
    if key == "LIVEKIT_API_KEY":  # the key is API + 16 hex; the registry row describes the secret
        return cls.prefix + secrets.token_hex(8)
    return secrets.token_hex(cls.hex_bytes)


def refusal_text(cls: SecretClass) -> str:
    if cls.refusal:
        return f"{cls.name} cannot rotate. {cls.refusal}"
    return f"{cls.name} is managed outside synapse and cannot be rotated here."


def add_parser(sub) -> None:
    p = sub.add_parser("rotate", help="rotate one secret class (plan only without --yes)")
    p.add_argument("cls", nargs="?", choices=[c.name for c in REGISTRY], metavar="CLASS")
    p.add_argument("--yes", action="store_true", help="apply the change")
    p.add_argument("--leaf-hours", type=int, help="leaf lifetime in hours (9 to 720); leaf only")
    p.add_argument("--list", action="store_true", help="print the classes and their safety")
    p.set_defaults(run=run)


def _overlay() -> str:
    return " ".join(f"{k}=1" for k in OVERLAYS if os.environ.get(k) == "1")


def _write_file(path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    path.chmod(0o600)


def _set_env_line(path, key: str, value: str) -> None:
    lines = path.read_text().splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.startswith(key + "="):
            lines[i] = f"{key}={value}" + line[len(line.rstrip("\r\n")):]  # keep this line's own ending
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{key}={value}\n")
    _write_file(path, "".join(lines))


def _podman_ok(ctx: Ctx) -> bool:
    try:
        return ctx.run(["podman", "volume", "ls"]).rc == 0
    except OSError:
        return False


def _sh(ctx: Ctx, *argv: str, pki: bool = False, step: str = ""):
    env = {**os.environ, **({"SYNAPSE_PKI_DIR": str(ctx.paths.pki_dir)} if pki else {})}
    try:
        return ctx.run(list(argv), env=env)
    except OSError as e:  # a missing .venv/bin/python or script
        return RunResult(1, f"{step or argv[-1]} could not run: {e.strerror or type(e).__name__}")


def _stack(paths: Paths, *args: str) -> list[str]:
    return ["sh", str(paths.root / "scripts/stack.sh"), *args]


def _apply_recreate(ctx: Ctx, c: SecretClass) -> int:
    services = " ".join(c.consumers)
    retry = f"{_overlay()} scripts/stack.sh recreate {services}".strip()
    if not _podman_ok(ctx):
        print(f"podman is not answering: {services} were not recreated; they pick the new value up at the next up", file=ctx.out)
        return 0
    ensure = f"{_overlay()} scripts/stack.sh ensure-secrets".strip()
    for argv, line in ((_stack(ctx.paths, "ensure-secrets"), ensure), (_stack(ctx.paths, "recreate", *c.consumers), retry)):
        r = _sh(ctx, *argv, step=f"stack.sh {argv[2]}")
        if r.rc != 0:
            if r.stdout.strip():
                print(r.stdout.rstrip(), file=ctx.err)
            print(f"value written; finish with: {line}", file=ctx.err)
            return 1
    print(f"recreated: {services}", file=ctx.out)
    return 0


def _pki(ctx: Ctx, *args: str):
    root = ctx.paths.root
    r = _sh(ctx, str(root / ".venv/bin/python"), str(root / "scripts/pki.py"), *args, pki=True, step="pki.py " + " ".join(args))
    if r.stdout.strip():
        print(r.stdout.rstrip(), file=ctx.out if r.rc == 0 else ctx.err)
    return r


def _restart_langfuse(ctx: Ctx) -> int:
    if os.environ.get("STACK_MTLS") != "1":
        print("no TLS stack is running (STACK_MTLS is not 1); nothing to restart", file=ctx.out)
        return 0
    print("restarting Langfuse onto the new certificates", file=ctx.out)
    r = _sh(ctx, "sh", str(ctx.paths.root / "scripts/restart_langfuse.sh"), step="restart_langfuse.sh")
    if r.rc != 0:
        print("Langfuse restart failed; run: STACK_MTLS=1 scripts/restart_langfuse.sh", file=ctx.err)
    return r.rc


def _after_pki(ctx: Ctx, is_ca: bool) -> None:
    customer = is_ca and os.environ.get("STACK_DEMO") == "1" and os.environ.get("STACK_MTLS") == "1"
    names = PY_SERVICES + (f" {CUSTOMER}" if customer else "")
    print("services pick up the new leaves within 30 seconds (Python TLS services, tts and Whisper reload on their own)", file=ctx.out)
    print("Langfuse is restarted by restart_langfuse.sh, only when STACK_MTLS=1", file=ctx.out)
    if is_ca:
        print("the agent reads its trust bundle only at start: recreate it before the old CA retires", file=ctx.out)
        print("customer needs a recreate only under the demo overlay (STACK_DEMO=1 and STACK_MTLS=1): it file-mounts the CA", file=ctx.out)
    print("if a service still serves the old certificate: " + f"{_overlay()} scripts/stack.sh recreate {names}".strip(), file=ctx.out)
    print("run `synapse doctor` (check services.certs) to confirm", file=ctx.out)


def _plan(ctx: Ctx, c: SecretClass, what: str, then: str) -> int:
    print(f"rotate {c.name} ({c.safety})\nchanges: {what}\n{then}", file=ctx.out)
    if (ov := _overlay()):
        print(f"env: {ov}", file=ctx.out)
    print("nothing changed; re-run with --yes to apply", file=ctx.out)
    return 3


def _rotate_pki(ctx: Ctx, c: SecretClass, args) -> int:
    ca_dir = ctx.paths.pki_dir / "ca"
    lf = "restarts Langfuse (STACK_MTLS=1)" if os.environ.get("STACK_MTLS") == "1" else "no TLS stack running: no restart"
    if c.name == "ca":
        try:
            ca = LocalCA.load(ca_dir)
        except (OSError, ValueError):
            print(f"no CA at {ca_dir}; run synapse init", file=ctx.err)
            return 3
        if not ca.has_next:
            print(f"no next CA yet: the roll window opens {(ca.not_after - CA_ROLL_BEFORE):%Y-%m-%d}", file=ctx.err)
            return 3
        if not args.yes:
            return _plan(ctx, c, f"{ca_dir}: the next CA becomes the issuer (pki.py renew --switch-issuer)", lf)
        r = _pki(ctx, "renew", "--switch-issuer")
        if r.rc != 0:
            return 1
        if _restart_langfuse(ctx):
            return 1
        _after_pki(ctx, True)
        print("re-trust the new CA: synapse trust-ca", file=ctx.out)
        return 0
    if args.leaf_hours is not None:
        try:
            validate_hours(str(args.leaf_hours))
        except ValueError as e:
            print(str(e), file=ctx.err)
            return 2
    if not args.yes:
        return _plan(ctx, c, f"{ctx.paths.pki_dir / 'live'}: every leaf is re-issued (pki.py renew --force)", lf)
    if args.leaf_hours is not None:
        write_leaf_hours(ctx.paths.pki_dir, args.leaf_hours)
        print(f"leaf hours {args.leaf_hours}: {ctx.paths.pki_dir / 'leaf_hours'}", file=ctx.out)
    if _pki(ctx, "renew", "--force").rc != 0 or _restart_langfuse(ctx):
        return 1
    _after_pki(ctx, False)
    return 0


def run(args, ctx: Ctx) -> int:
    if args.list:
        for c in REGISTRY:
            print(f"{c.name}  {c.safety}  {','.join(c.consumers) or '-'}", file=ctx.out)
        return 0
    if not args.cls:
        print("usage: synapse rotate CLASS [--yes]; synapse rotate --list shows the classes", file=ctx.err)
        return 2
    c = by_name(args.cls)
    if c.safety in ("data-tied", "external"):
        print(refusal_text(c), file=ctx.err)
        return 3
    if c.kind == "pki":
        return _rotate_pki(ctx, c, args)
    where = {"file": c.location, "env": f"{ctx.paths.env_file.name} ({c.location})", "audit": f"{c.location}: a new key id is added, old ones stay"}[c.kind]
    if not args.yes:
        return _plan(ctx, c, where, f"recreates: {' '.join(c.consumers)}")
    root = ctx.paths.root
    if c.kind == "file":
        _write_file(root / c.location, new_value(c) + "\n")
    elif c.kind == "env":
        for k in c.location.split(","):
            _set_env_line(ctx.paths.env_file, k, new_value(c, k))
    else:
        r = _sh(ctx, str(root / ".venv/bin/python"), str(root / "scripts/audit_verify.py"), "keygen", "--key-dir", str(root / c.location), step="audit_verify.py keygen")
        if r.rc != 0:
            if r.stdout.strip():
                print(r.stdout.rstrip(), file=ctx.err)
            print("audit key was not added", file=ctx.err)
            return 1
        print(f"added key id {r.stdout.strip()}; older key ids are kept", file=ctx.out)
    print(f"rotated {c.name}: {where}", file=ctx.out)
    rc = _apply_recreate(ctx, c)
    if c.name == "viewer-password":
        print("run scripts/stack.sh up to re-seed the viewer login", file=ctx.out)
    return rc
