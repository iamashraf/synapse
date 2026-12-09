"""Read-only health check of the secrets and certificates. Prints names, paths and dates; never a value."""
import hashlib
import json
import os
import re
import ssl
import stat
from dataclasses import asdict, dataclass
from datetime import timedelta
from itertools import combinations
from pathlib import Path

from scripts.pki import folders
from scripts.wt_cert import RENEW_BEFORE, expiry as wt_expiry
from synapse.audit.keys import KeyRing
from synapse.pki.leafhours import read_leaf_hours, validate_hours
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import LEAF_RENEW_BEFORE
from synapse.pki.store import expiry
from synapse.setup.ctx import Ctx
from synapse.setup.paths import env_values
from synapse.setup.registry import ENV_KEYS, REGISTRY
from synapse.setup.trust import keychain_trusted

BRIEF = ("env.file", "env.keys", "secret.files", "audit.keys")
SERVICES = (("langfuse", 3000), ("callstate", 8800))


@dataclass(frozen=True)
class Check:
    id: str
    status: str
    detail: str
    hint: str = ""


def fetch_cert(addr: tuple[str, int], **kw) -> str:
    return ssl.get_server_certificate(addr, **kw)


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def _names(items) -> str:
    return ", ".join(items)


def _file_classes():
    return [(c, ctx_path) for c in REGISTRY if c.kind == "file" and (ctx_path := c.location)]


def env_file(ctx: Ctx) -> Check:
    p = ctx.paths.env_file
    if not p.exists():
        return Check("env.file", "fail", f"{p} is missing", "run `synapse init`")
    m = _mode(p)
    if m != 0o600:
        return Check("env.file", "fail", f"{p} has mode {m:o}, expected 600", f"chmod 600 {p}")
    return Check("env.file", "ok", f"{p} mode 600")


def env_keys(ctx: Ctx) -> Check:
    have = env_values(ctx.paths.env_file)
    bad = [k for k in ENV_KEYS if not have.get(k)]
    if bad:
        return Check("env.keys", "fail", f"missing or empty: {_names(bad)}", "run `synapse init` (data-tied keys need the original value put back)")
    return Check("env.keys", "ok", f"{len(ENV_KEYS)} keys present")


def secret_files(ctx: Ctx) -> Check:
    bad = []
    for c, loc in _file_classes():
        p = ctx.paths.root / loc
        if not p.is_file():
            if c.name == "dob-pepper" and os.environ.get("STACK_DEMO") != "1":
                continue
            bad.append(f"{c.name} (missing)")
        elif _mode(p) != 0o600:
            bad.append(f"{c.name} (mode {_mode(p):o})")
        elif loc.startswith(".secrets/") and _mode(p.parent) != 0o700:
            bad.append(f"{c.name} (directory mode {_mode(p.parent):o})")
    if bad:
        return Check("secret.files", "fail", _names(bad), "run `synapse init`; fix modes with chmod 600 (files) and 700 (directories)")
    return Check("secret.files", "ok", "all secret files present, mode 600")


def tokens_distinct(ctx: Ctx) -> Check:
    vals = {}
    for c, loc in _file_classes():
        if c.name != "dob-pepper" and (p := ctx.paths.root / loc).is_file():
            vals[c.name] = p.read_text().strip()
    same = [f"{a} = {b}" for a, b in combinations(vals, 2) if vals[a] and vals[a] == vals[b]]
    if same:
        return Check("tokens.distinct", "fail", f"equal token values: {_names(same)}", "rotate one of them with `synapse rotate CLASS`")
    return Check("tokens.distinct", "ok", f"{len(vals)} tokens pairwise different")


def audit_keys(ctx: Ctx) -> Check:
    bad = []
    for c in (c for c in REGISTRY if c.kind == "audit"):
        d = ctx.paths.root / c.location
        try:
            KeyRing(d)
        except ValueError as e:
            bad.append(f"{c.name}: {e}")
            continue
        if _mode(d) != 0o700:
            bad.append(f"{c.name}: directory mode {_mode(d):o}")
    if bad:
        return Check("audit.keys", "fail", "; ".join(bad), "run `synapse init`; chmod 700 the directory")
    return Check("audit.keys", "ok", "each audit ring has a key, files 600, directory 700")


def _ca(ctx: Ctx):
    try:
        return LocalCA.load(ctx.paths.pki_dir / "ca")
    except (OSError, ValueError):
        return None


def pki_ca(ctx: Ctx) -> Check:
    ca = _ca(ctx)
    if ca is None:
        return Check("pki.ca", "fail", f"no CA at {ctx.paths.pki_dir / 'ca'}", "run `synapse init`")
    left = ca.not_after - ctx.now()
    if left <= timedelta(0):
        return Check("pki.ca", "fail", f"CA expired {ca.not_after:%Y-%m-%d}", "run `synapse rotate ca`")
    if left < timedelta(days=30):
        return Check("pki.ca", "warn", f"CA expires {ca.not_after:%Y-%m-%d} ({left.days} days)", "run `synapse rotate ca`")
    return Check("pki.ca", "ok", f"CA expires {ca.not_after:%Y-%m-%d}")


def pki_phase2(ctx: Ctx) -> Check:
    ca = _ca(ctx)
    if ca is None:
        return Check("pki.phase2", "skip", "no CA")
    if ca.has_next and ca.not_after - ctx.now() < timedelta(days=7):
        return Check("pki.phase2", "fail", "the next CA is prepared but is not the issuer and the CA expires within 7 days",
                     "run `synapse rotate ca` (a stack restart alone does not switch it)")
    return Check("pki.phase2", "ok", "no pending CA switch")


def pki_leaves(ctx: Ctx) -> Check:
    found = expiry(ctx.paths.pki_dir / "live")
    now = ctx.now()
    wanted = [f for f, _, _ in folders()]
    missing = [f for f in wanted if f not in found]
    have = {f: found[f] for f in wanted if f in found}
    short = [f for f, t in have.items() if t - now < timedelta(hours=1)]
    soon = [f for f, t in have.items() if timedelta(hours=1) <= t - now < LEAF_RENEW_BEFORE]
    if missing or short:
        return Check("pki.leaves", "fail", _names([f"{f} (missing)" for f in missing] + [f"{f} (expires within 1h)" for f in short]),
                     "run `synapse init` (or `scripts/pki.py renew`)")
    if soon:
        return Check("pki.leaves", "warn", f"{len(soon)} leaves expire within {LEAF_RENEW_BEFORE.total_seconds() / 3600:g}h, so the renewer is not renewing them", "the watcher renews them; run `scripts/pki.py renew` if it is down")
    return Check("pki.leaves", "ok", f"{len(have)} leaves valid")


def pki_leaf_hours(ctx: Ctx) -> Check:
    if (env := os.environ.get("SYNAPSE_PKI_LEAF_HOURS")):
        try:
            return Check("pki.leaf_hours", "ok", f"leaf hours {validate_hours(env)} (from SYNAPSE_PKI_LEAF_HOURS)")
        except ValueError as e:
            return Check("pki.leaf_hours", "fail", str(e), "fix or unset SYNAPSE_PKI_LEAF_HOURS")
    try:
        raw = read_leaf_hours(ctx.paths.pki_dir)
    except OSError as e:
        return Check("pki.leaf_hours", "fail", f"leaf_hours unreadable: {e.strerror}")
    if raw is not None:
        try:
            return Check("pki.leaf_hours", "ok", f"leaf hours {validate_hours(raw)}")
        except ValueError as e:
            return Check("pki.leaf_hours", "fail", str(e), "fix or delete the leaf_hours file, or run `synapse init --leaf-hours N`")
    if any(t - ctx.now() > timedelta(hours=25) for t in expiry(ctx.paths.pki_dir / "live").values()):
        return Check("pki.leaf_hours", "warn", "leaves live longer than 25h but there is no leaf_hours file",
                     "run `synapse init --leaf-hours N` so renewals keep that lifetime")
    return Check("pki.leaf_hours", "ok", "default 24h leaves, no file needed")


def pki_modes(ctx: Ctx) -> Check:
    live = ctx.paths.pki_dir / "live"
    bad = []
    if live.is_dir() and _mode(live) != 0o700:
        bad.append("live (directory)")
    for d in sorted(live.iterdir()) if live.is_dir() else []:
        if d.is_dir() and _mode(d) != 0o700:
            bad.append(f"{d.name} (directory mode {_mode(d):o})")
        if (k := d / "tls.key").exists() and _mode(k) != 0o600:
            bad.append(f"{d.name} (tls.key mode {_mode(k):o})")
    if bad:
        return Check("pki.modes", "fail", _names(bad), "chmod 600 the keys and 700 the directories")
    return Check("pki.modes", "ok", "tls.key files 600, directories 700")


def _quic_on(ctx: Ctx) -> bool:
    """As scripts/stack.sh: STACK_QUIC from the shell, else the remembered choice, else on under STACK_MTLS=1."""
    v = os.environ.get("STACK_QUIC")
    if v is None:
        try:
            v = (ctx.paths.root / "results/stack/choice.STACK_QUIC").read_text().strip()
        except OSError:
            v = "1" if os.environ.get("STACK_MTLS") == "1" else "0"
    return v == "1"


def pki_webtransport(ctx: Ctx) -> Check:
    if not _quic_on(ctx):
        return Check("pki.webtransport", "skip", "QUIC is off (STACK_QUIC=0 or no STACK_MTLS=1)")
    end = wt_expiry(ctx.paths.pki_dir / "webtransport")
    hint = "run `scripts/stack.sh recreate livekit callstate` (it renews the pair)"
    if end is None:
        return Check("pki.webtransport", "fail", f"no WebTransport certificate at {ctx.paths.pki_dir / 'webtransport'}", hint)
    left = end - ctx.now()
    if left <= timedelta(0):
        return Check("pki.webtransport", "fail", f"WebTransport certificate expired {end:%Y-%m-%d}", hint)
    if left < RENEW_BEFORE:
        return Check("pki.webtransport", "warn", f"WebTransport certificate expires {end:%Y-%m-%d} ({left.days} days)", hint)
    return Check("pki.webtransport", "ok", f"WebTransport certificate expires {end:%Y-%m-%d}")


def ant_login(ctx: Ctx) -> Check:
    p = ctx.paths.ant_dir / "credentials/default.json"
    if not p.is_file():
        return Check("ant.login", "warn", f"{p} is missing", "log in with the ant CLI if you use the ant profile")
    if _mode(p) != 0o600:
        return Check("ant.login", "fail", f"{p} has mode {_mode(p):o}, expected 600", f"chmod 600 {p}")
    return Check("ant.login", "ok", f"{p} mode 600")


def keychain_trust(ctx: Ctx) -> Check:
    if not (ctx.paths.pki_dir / "ca/ca.crt").exists():
        return Check("keychain.trust", "skip", "no CA")
    t = keychain_trusted(ctx)
    if t is None:
        return Check("keychain.trust", "skip", "not macOS")
    if t:
        return Check("keychain.trust", "ok", "the keychain trusts the local CA")
    return Check("keychain.trust", "fail", "the keychain does not trust the local CA", "run `synapse trust-ca`")


def watcher_alive(ctx: Ctx) -> Check:
    pf = ctx.paths.watcher_pidfile
    if not pf.exists():
        if not (ctx.paths.pki_dir / "live").is_dir():
            return Check("watcher.alive", "skip", "no certificates yet")
        return Check("watcher.alive", "warn", f"no pidfile {pf}", "scripts/stack.sh up starts the renewer")
    pid = pf.read_text().strip()
    r = ctx.run(["ps", "-p", pid, "-o", "command="]) if re.fullmatch(r"\d+", pid) else None
    if r and r.rc == 0 and "scripts/pki.py watch" in r.stdout:
        return Check("watcher.alive", "ok", f"renewer running (pid {pid})")
    return Check("watcher.alive", "warn", "the certificate renewer is not running", "scripts/stack.sh up starts it")


def services_certs(ctx: Ctx) -> Check:
    stale, seen = [], 0
    for name, port in SERVICES:
        crt = ctx.paths.pki_dir / f"live/{name}-server/tls.crt"
        try:
            served = fetch_cert(("127.0.0.1", port), timeout=2)
            disk = crt.read_text()
        except (OSError, ssl.SSLError):
            continue
        seen += 1
        fp = lambda pem: hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip().split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n")).hexdigest()
        if fp(served) != fp(disk):
            stale.append(name)
    if stale:
        return Check("services.certs", "fail", f"serving an old certificate: {_names(stale)}", "restart the service")
    return Check("services.certs", "ok" if seen else "skip", "served certificates match" if seen else "no service listening")


CHECKS = {f.__name__.replace("_", ".", 1): f for f in (
    env_file, env_keys, secret_files, tokens_distinct, audit_keys, pki_ca, pki_phase2, pki_leaves, pki_leaf_hours,
    pki_modes, pki_webtransport, ant_login, keychain_trust, watcher_alive, services_certs)}


def run_checks(ctx: Ctx, *, brief: bool = False) -> list[Check]:
    ids = set(BRIEF) | ({"pki.ca"} if os.environ.get("STACK_MTLS") == "1" else set())
    out = []
    for cid, f in CHECKS.items():
        if brief and cid not in ids:
            continue
        try:
            out.append(f(ctx))
        except Exception as e:  # class name only: a message could carry a path or a value
            out.append(Check(cid, "fail", f"check crashed: {type(e).__name__}", "fix the file it reads, then run doctor again"))
    return out


def render_text(root: Path, checks: list[Check]) -> str:
    lines = [f"checking {root}"]
    for c in checks:
        lines.append(f"{c.status.upper():5} {c.id}: {c.detail}")
        if c.hint:
            lines.append(f"      {c.hint}")
    return "\n".join(lines) + "\n"


def render_json(root: Path, checks: list[Check]) -> str:
    return json.dumps({"root": str(root), "ok": all(c.status != "fail" for c in checks), "checks": [asdict(c) for c in checks]}, indent=2) + "\n"


def add_parser(sub) -> None:
    p = sub.add_parser("doctor", help="read-only check of secrets and certificates")
    p.add_argument("--json", action="store_true")
    p.add_argument("--brief", action="store_true", help="presence checks only")
    p.set_defaults(run=run)


def run(args, ctx: Ctx) -> int:
    checks = run_checks(ctx, brief=args.brief)
    ctx.out.write((render_json if args.json else render_text)(ctx.paths.root, checks))
    return 1 if any(c.status == "fail" for c in checks) else 0
