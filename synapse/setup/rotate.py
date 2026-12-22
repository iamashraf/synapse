"""Rotate one secret class. Prints class names and paths; never a value. Without --yes it only prints the plan."""
import os
import secrets
import subprocess

from synapse.pki.leafhours import validate_hours, write_leaf_hours
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import CA_ROLL_BEFORE
from synapse.setup.ctx import Ctx, RunResult, podman_ok
from synapse.setup.init import _names, present
from synapse.setup.paths import pki_argv, pki_env, stack_argv
from synapse.setup.registry import REGISTRY, SecretClass, by_name

OVERLAYS = ("STACK_DEMO", "STACK_MTLS", "STACK_CONSOLE_TLS", "STUDIO_USE_ANT_LOGIN")
PY_SERVICES = "callstate console memory knowledge observer tts livekit-tls studio studio-assistant agent"
CUSTOMER = "customer"


def new_value(cls: SecretClass, key: str | None = None) -> str:
    if key == "LIVEKIT_API_KEY":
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
    return " ".join([f"{k}=1" for k in OVERLAYS if os.environ.get(k) == "1"] + (["SYNAPSE_MODEL_PROFILE=local"] if _local_shell() else []))


def _local_shell() -> bool:
    return os.environ.get("SYNAPSE_MODEL_PROFILE") == "local"


def _write_file(path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)  # the umask can only tighten the create mode; this makes it exact before any byte is written
        f.write(text)
        f.flush()
        os.fsync(f.fileno())  # .env holds data-tied values: a power cut after the rename must not leave it empty
    os.replace(tmp, path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _set_env_line(path, key: str, value: str) -> None:
    lines = path.read_text().splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.startswith(key + "="):
            lines[i] = f"{key}={value}" + line[len(line.rstrip("\r\n")):]
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{key}={value}\n")
    _write_file(path, "".join(lines))


def _sh(ctx: Ctx, *argv: str, pki: bool = False, step: str = "", leaf_hours: int | None = None):
    env = pki_env(ctx.paths, leaf_hours) if pki else dict(os.environ)
    try:
        return ctx.run(list(argv), env=env)
    except subprocess.TimeoutExpired:
        return RunResult(1, f"{step or argv[-1]} timed out")
    except OSError as e:
        return RunResult(1, f"{step or argv[-1]} could not run: {e.strerror or type(e).__name__}")


def _apply_recreate(ctx: Ctx, c: SecretClass) -> int:
    services = " ".join(c.consumers)
    retry = f"{_overlay()} scripts/stack.sh recreate {services}".strip()
    if not podman_ok(ctx):
        print(f"podman is not answering: {services} were not recreated; they pick the new value up at the next up", file=ctx.out)
        return 0
    ensure = f"{_overlay()} scripts/stack.sh ensure-secrets".strip()
    before = present(ctx.paths)
    for argv, line in ((stack_argv(ctx.paths, "ensure-secrets"), ensure), (stack_argv(ctx.paths, "recreate", *c.consumers), retry)):
        r = _sh(ctx, *argv, step=f"stack.sh {argv[2]}")
        if r.rc != 0:
            if r.stdout.strip():
                print(r.stdout.rstrip(), file=ctx.err)
            print(f"value written; finish with: {line}", file=ctx.err)
            return 1
        if argv[2] == "ensure-secrets" and (made := present(ctx.paths) - before):
            print(f"created: {_names(made)}", file=ctx.out)
    print(f"recreated: {services}", file=ctx.out)
    return 0


def _stack_prefix(ctx: Ctx) -> str | None:
    """The overlay env the RUNNING stack was started with when the shell's differs; None when nothing is detected
    (no podman, a podman timeout, or no synapse container running: a stopped or fresh stack is never refused)."""
    try:
        r = ctx.run(["podman", "ps", "--format", "{{.Names}}"])
    except (OSError, subprocess.SubprocessError):
        return None
    up = set(r.stdout.split())
    if r.rc != 0 or not any(n.startswith("synapse-") for n in up):
        return None
    want = [k for k, name in (("STACK_DEMO", "synapse-demo-crm-1"), ("STACK_MTLS", "synapse-langfuse-tls-1"),
                              ("STACK_CONSOLE_TLS", "synapse-console-tls-1"))
            if name in up or (k == "STACK_CONSOLE_TLS" and os.environ.get(k) == "1")]
    local = "synapse-model-relay-1" in up  # stack.sh adds model-relay only under SYNAPSE_MODEL_PROFILE=local
    if want == [k for k in ("STACK_DEMO", "STACK_MTLS", "STACK_CONSOLE_TLS") if os.environ.get(k) == "1"] and local == _local_shell():
        return None
    return " ".join([f"{k}=1" for k in want] + (["SYNAPSE_MODEL_PROFILE=local"] if local else [])) + (" STUDIO_USE_ANT_LOGIN=1" if os.environ.get("STUDIO_USE_ANT_LOGIN") == "1" else "")


def _refuse_posture(ctx: Ctx, c: SecretClass, args) -> bool:
    prefix = _stack_prefix(ctx)
    if prefix is None:
        return False
    flag = f" --leaf-hours {args.leaf_hours}" if args.leaf_hours is not None else ""
    cmd = f"{prefix} scripts/synapse rotate {c.name}{flag} --yes".strip()
    print(f"a running stack was started with {prefix.strip() or 'no STACK_DEMO or STACK_MTLS overlay'}; this shell differs, "
          f"so nothing was changed. Re-run: {cmd}", file=ctx.err)
    return True


def _pki(ctx: Ctx, *args: str, leaf_hours: int | None = None):
    r = _sh(ctx, *pki_argv(ctx.paths, *args), pki=True, step="pki.py " + " ".join(args), leaf_hours=leaf_hours)
    if r.stdout.strip():
        print(r.stdout.rstrip(), file=ctx.out if r.rc == 0 else ctx.err)
    return r


def _restart_langfuse(ctx: Ctx) -> int:
    if os.environ.get("STACK_MTLS") != "1":
        print("no mTLS stack detected (STACK_MTLS is not 1); nothing to restart", file=ctx.out)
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
    print("Langfuse is restarted and callstate-postgres reloaded by restart_langfuse.sh, only when STACK_MTLS=1", file=ctx.out)
    if is_ca:
        agent = "agent" + (f" {CUSTOMER}" if customer else "")
        print("long-running TLS servers keep accepting client certificates from the old CA until they restart; if the old CA key leaked, "
              f"recreate them all: {_overlay()} scripts/stack.sh recreate".strip() + f" {names}", file=ctx.out)
        print("livekit-tls serves a leaf from the new CA within 30 seconds and an agent started earlier trusts only the old CA: "
              "recreate it right now, not later", file=ctx.out)
        print(f"{_overlay()} scripts/stack.sh recreate {agent}".strip(), file=ctx.out)
        print("customer needs a recreate only under the demo overlay (STACK_DEMO=1 and STACK_MTLS=1): it file-mounts the CA", file=ctx.out)
        if os.environ.get("STACK_MTLS") == "1":  # no check shows the collector's client reloads its CA file: recreate it, telemetry on
            print("with telemetry on (stack.sh otel), recreate otel-collector so its client trusts the new CA:", file=ctx.out)
            print(f"STACK_OTEL=1 {_overlay()} scripts/stack.sh recreate otel-collector", file=ctx.out)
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
            opens = ca.not_after - CA_ROLL_BEFORE
            if ctx.now() < opens:
                print(f"no next CA yet: the roll window opens {opens:%Y-%m-%d}", file=ctx.err)
            else:
                leaf = f"{_overlay()} scripts/synapse rotate leaf --yes".strip()
                print(f"the roll window is open but no next CA is prepared (no renewer is running): run `{leaf}` "
                      "(or `.venv/bin/python scripts/pki.py renew`) to prepare it, then run rotate ca again", file=ctx.err)
            return 3
        if not args.yes:
            return _plan(ctx, c, f"{ca_dir}: the next CA becomes the issuer (pki.py renew --switch-issuer)", lf)
        if _refuse_posture(ctx, c, args):
            return 3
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
    if _refuse_posture(ctx, c, args):
        return 3
    if args.leaf_hours is not None:
        write_leaf_hours(ctx.paths.pki_dir, args.leaf_hours)
        print(f"leaf hours {args.leaf_hours}: {ctx.paths.pki_dir / 'leaf_hours'}", file=ctx.out)
    if _pki(ctx, "renew", "--force", leaf_hours=args.leaf_hours).rc != 0 or _restart_langfuse(ctx):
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
        return _plan(ctx, c, where, f"recreates: {' '.join(c.consumers) or 'nothing'}")
    root = ctx.paths.root
    if (c.kind == "env" and not ctx.paths.env_file.is_file()) or (c.kind == "file" and not (root / c.location).parent.is_dir()):
        print(f"{c.name}: {ctx.paths.env_file if c.kind == 'env' else (root / c.location).parent} is missing; run synapse init", file=ctx.err)
        return 1
    if c.consumers and _refuse_posture(ctx, c, args):
        return 3
    if c.consumers and podman_ok(ctx):
        r = _sh(ctx, *stack_argv(ctx.paths, "precheck", *c.consumers), step="stack.sh precheck")
        if r.rc != 0:
            if r.stdout.strip():
                print(r.stdout.rstrip(), file=ctx.err)
            print(f"{c.name} was not rotated: nothing written, nothing restarted", file=ctx.err)
            return 1
    if c.kind == "file":
        # stack.sh write_secret makes the traces token with no newline, and the collector's bearertokenauth may compare the raw bytes
        _write_file(root / c.location, new_value(c) + ("" if c.name == "otel-traces-token" else "\n"))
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
    if not c.consumers:
        print({"viewer-password": "run STACK_MTLS=1 scripts/stack.sh up (with the stack's overlays) to re-seed the viewer login",
               "test-reset-token": "no service was recreated: run `scripts/stack.sh recreate callstate` (with the stack's overlays) for a running test posture, or the next `STACK_MTLS=1 scripts/stack.sh up --test`",
               "callstate-pg-admin": "nothing was recreated: Postgres reads it only at its first initialisation, and the superuser has no TCP login",
               "otel-traces-token": "nothing was recreated: with telemetry on (stack.sh otel), the collector and studio-assistant take the new "
               "token only together: " + " ".join(["STACK_OTEL=1", *_overlay().split(), "scripts/stack.sh recreate otel-collector studio-assistant"]),
               }[c.name], file=ctx.out)
        return 0
    return _apply_recreate(ctx, c)
