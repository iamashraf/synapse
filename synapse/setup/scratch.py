"""Wipe Synapse's own state back to a first run: its named volumes, the host state under results/stack, and the seed credentials and
voiceprint pair that name rows in those volumes. Keeps the rest of .secrets, .pki, .env, models, the ant login and every cache.
Langfuse (shared with other tenants) only with --langfuse."""
import os
import shutil
import subprocess
from pathlib import Path

from synapse.setup import compose
from synapse.setup.ctx import Ctx, RunResult
from synapse.setup.paths import stack_argv

PHRASE = "scratch-reset"
PHRASE_LANGFUSE = "WIPE-ALL-TENANTS"
# .secrets/seed (operator, bootstrap and bank credentials) and the voiceprint store with its key name rows of the wiped volumes:
# kept, `scripts/seed staff` signs in with a dead password and `seed voice` sees C2001 enrolled. stack.sh up remakes the folders.
HOST_DIRS = ("results/stack/callstate", "results/stack/memory", "results/stack/knowledge", "results/stack/otel",
             ".secrets/seed", ".secrets/demo/voiceprint", ".secrets/demo/voiceprint-key")
HOST_GLOBS = ("results/stack/*.log", "results/stack/*.pid", "results/stack/warm-stt.wav", ".secrets/demo/seed-callers.env")
KEPT = (".secrets (other files), .pki, .env", "models and the Hugging Face cache", "the ant login", "results/stack/connectors, staff_token, choice.*",
        "results/demo-out, backups, evals, providers, test-runs",
        "results/audit.jsonl and data/console (call-state and console run on the host, outside compose; the stack never reads them)",
        "results/session-live-requests.log (request counts of tests/test_session_live.py)",
        # shortcut: flows/ is still bind-mounted (D4a not built); a volume would join the wipe list through compose.volume_names
        "flows/ (tracked; the console writes flow edits, registry.json, entrypoints.json and audit.jsonl into it, so they survive "
        "this reset: see git status flows/)")
LOUD = """WARNING: --langfuse deletes the whole Langfuse instance: every organization, project and trace, not only Synapse's.
It is shared with other tenants (for example the sibling project agent). Their traces cannot be recovered."""


def add_parser(sub) -> None:
    p = sub.add_parser("scratch-reset", help="wipe all Synapse app state to a first run (prints the list; --confirm to do it)")
    p.add_argument("--dry-run", action="store_true", help="print what would be removed, change nothing, exit 3 if anything would be")
    p.add_argument("--confirm", metavar="PHRASE", help=f"type {PHRASE} (or {PHRASE_LANGFUSE} with --langfuse) to run the wipe")
    p.add_argument("--langfuse", action="store_true", help="also delete the shared Langfuse volumes")
    p.set_defaults(run=run)


def _podman(ctx: Ctx, *argv: str) -> RunResult:
    try:
        return ctx.run(["podman", *argv])
    except (OSError, subprocess.SubprocessError) as e:
        return RunResult(1, str(e))


def volume_plan(ctx: Ctx, langfuse: bool, project: str) -> tuple[list[tuple[str, bool | None]], bool]:
    """(volume name, exists or None when podman cannot say) for every volume in scope, and whether podman answered."""
    names = [v for v in compose.volume_names(ctx.paths.root) if langfuse or not v.startswith("langfuse_")]
    have = _podman(ctx, "volume", "ls", "--format", "{{.Name}}")
    present = set(have.stdout.split()) if have.rc == 0 else None
    return [(f"{project}_{v}", None if present is None else f"{project}_{v}" in present) for v in names], present is not None


def host_plan(ctx: Ctx) -> list[Path]:
    root = ctx.paths.root
    found = [root / d for d in HOST_DIRS] + [p for g in HOST_GLOBS for p in sorted(root.glob(g))]
    found += [ctx.paths.roster, root / "secrets/demo-roster.md"]
    return [p for p in found if p.exists() or p.is_symlink()]


def tenants(ctx: Ctx, project: str) -> str:
    pw = ctx.paths.secrets_dir / "langfuse/postgres_password"
    try:
        env = {**os.environ, "PGPASSWORD": pw.read_text().strip()}
    except OSError:
        return "Langfuse is not reachable, so the tenants cannot be listed"
    sql = "SELECT o.name || ' / ' || p.name FROM projects p JOIN organizations o ON o.id = p.org_id ORDER BY 1"
    try:
        r = ctx.run(["podman", "exec", "-i", "-e", "PGPASSWORD", f"{project}-langfuse-postgres-1", "psql", "-At", "-U", "postgres", "-d", "postgres", "-c", sql], env=env)
    except (OSError, subprocess.SubprocessError):
        r = RunResult(1, "")
    if r.rc != 0:
        return "Langfuse is not reachable, so the tenants cannot be listed"
    return "organization / project present:\n" + "".join(f"  {line}\n" for line in r.stdout.splitlines())


def _inside(root: Path, p: Path) -> bool:
    """The path and everything it resolves to stay inside the repo: a symlink out of it is never followed."""
    return not p.is_symlink() and p.resolve().is_relative_to(root.resolve())


def run(args, ctx: Ctx) -> int:
    project = os.environ.get("COMPOSE_PROJECT", "synapse")
    vols, known = volume_plan(ctx, args.langfuse, project)
    hosts = host_plan(ctx)
    todo = [n for n, e in vols if e is not False]
    out = ctx.out
    if args.langfuse:
        print(LOUD, file=out)
        print(tenants(ctx, project), file=out)
    print("volumes to remove:" + ("" if known else " (podman did not answer: presence unknown)"), file=out)
    for n, e in vols:
        print(f"  {n}" + ("" if e else "  (absent)" if e is False else "  (unknown)"), file=out)
    print("host state to remove:", file=out)
    for p in hosts:
        print(f"  {p.relative_to(ctx.paths.root) if p.is_relative_to(ctx.paths.root) else p}", file=out)
    print("kept: " + "; ".join(KEPT), file=out)
    if not args.langfuse:
        print("kept: the Langfuse volumes (shared; add --langfuse to delete them)", file=out)
    if args.dry_run:
        return 3 if todo or hosts else 0
    phrase = PHRASE_LANGFUSE if args.langfuse else PHRASE
    if args.confirm != phrase:
        print(f"nothing changed: add --confirm {phrase} to run it", file=ctx.err)
        return 2
    if not known:
        print("podman did not answer (is the machine running?); nothing changed", file=ctx.err)
        return 2
    bad = [p for p in hosts if not _inside(ctx.paths.root, p)]
    if bad:
        print(f"refusing: {bad[0]} resolves outside the repo; nothing changed", file=ctx.err)
        return 2
    if ctx.paths.env_file.exists():  # without .env nothing was ever started, and down would refuse
        r = ctx.run(stack_argv(ctx.paths, "down"), env={**os.environ, "STACK_CONFIRM_DESTROY": "1"}, tty=True)
        if r.rc != 0:
            print("stack down failed; nothing deleted", file=ctx.err)
            return 1
    rc = 0
    for n in todo:
        if _podman(ctx, "volume", "rm", n).rc == 0:
            print(f"removed volume {n}", file=out)
        else:
            print(f"could not remove volume {n}", file=ctx.err)
            rc = 1
    for p in hosts:
        shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        print(f"removed {p}", file=out)
    print("scratch reset done" if rc == 0 else "scratch reset finished with failures (above); a rerun is safe", file=out)
    return rc
