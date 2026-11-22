import os
import shlex
import subprocess

from synapse.setup.ctx import Ctx
from synapse.setup.paths import Paths


def keychain_trusted(ctx: Ctx) -> bool | None:
    """Whether the macOS keychain trusts the local CA; None off macOS."""
    if ctx.platform != "darwin":
        return None
    return ctx.run(["security", "verify-cert", "-c", str(ctx.paths.pki_dir / "ca/ca.crt"), "-p", "ssl"]).rc == 0


def trust_command(paths: Paths) -> list[str]:
    """The login-keychain command the tutorial documents: never sudo, never the system keychain."""
    keychain = os.path.expanduser("~/Library/Keychains/login.keychain-db")
    return ["security", "add-trusted-cert", "-p", "ssl", "-r", "trustRoot", "-k", keychain, str(paths.pki_dir / "ca/ca.crt")]


def add_parser(sub) -> None:
    p = sub.add_parser("trust-ca", help="trust the local CA in the login keychain (prints the command without --yes)")
    p.add_argument("--yes", action="store_true", help="run the command")
    p.set_defaults(run=run)


def run(args, ctx: Ctx) -> int:
    ca = ctx.paths.pki_dir / "ca/ca.crt"
    if not ca.exists():
        print(f"no CA at {ca}; run synapse init", file=ctx.err)
        return 1
    cmd = trust_command(ctx.paths)
    if ctx.platform != "darwin":
        print(f"the keychain is macOS only; trust {ca} with your system's tools. macOS command:\n{shlex.join(cmd)}", file=ctx.out)
        return 3
    if keychain_trusted(ctx):
        print("already trusted", file=ctx.out)
        return 0
    print(shlex.join(cmd), file=ctx.out)
    if not args.yes:
        print("run it yourself, or re-run with --yes", file=ctx.out)
        return 0
    print("running it now; macOS may ask for your password", file=ctx.out)
    try:
        r = ctx.run(cmd)
    except (OSError, subprocess.SubprocessError) as e:  # real_runner times out after 120 s
        print(f"add-trusted-cert could not run ({type(e).__name__}); run the command above yourself", file=ctx.err)
        return 1
    if r.rc != 0:
        if r.stdout.strip():
            print(r.stdout.rstrip(), file=ctx.err)
        print("add-trusted-cert failed; run the command above yourself", file=ctx.err)
        return 1
    print("trusted", file=ctx.out)
    return 0
