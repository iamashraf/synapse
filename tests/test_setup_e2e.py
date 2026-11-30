import io
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography import x509

from synapse.setup import cli, doctor
from synapse.setup.ctx import Ctx, real_runner
from synapse.setup.paths import Paths
from tests.setup_helpers import assert_no_leak
from tests.test_stack_setup_cmds import REPO, make_root

# results/ is deliberately not guarded: a running stack writes there
NAMES = (".pki", ".secrets", ".env")
GUARDED = [(REPO / n) for n in NAMES]
# the live checkout is opt-in (SYNAPSE_E2E_LIVE_ROOT=<path>)
if os.environ.get("SYNAPSE_E2E_LIVE_ROOT"):
    GUARDED += [Path(os.environ["SYNAPSE_E2E_LIVE_ROOT"]) / n for n in NAMES]


def fingerprint():
    """Name, size and mtime of each guarded file (never content). .pki/live is skipped: a running watcher renews it."""
    out = {}
    for p in GUARDED:
        if not p.exists():
            out[str(p)] = None
            continue
        files = [p] if p.is_file() else sorted(q for q in p.rglob("*") if q.is_file() and not q.is_symlink() and not (p.name == ".pki" and q.relative_to(p).parts[0] == "live"))
        out[str(p)] = [(str(q), q.stat().st_size, q.stat().st_mtime_ns) for q in files]
    return out


def e2e_world(tmp_path, monkeypatch):
    root, env, _log = make_root(tmp_path)
    (root / "scripts/pki.py").symlink_to(REPO / "scripts/pki.py")
    b = tmp_path / "bin"
    (b / "podman").write_text('#!/bin/sh\n[ "$1 $2" = "volume ls" ] && exit 0\nexit 0\n')
    pki, ant = tmp_path / "pki", tmp_path / "ant"
    for k, v in {"PATH": env["PATH"], "HOME": str(tmp_path), "SYNAPSE_PKI_DIR": str(pki), "SYNAPSE_ANT_DIR": str(ant), "SYNAPSE_ROOT": str(root)}.items():
        monkeypatch.setenv(k, v)
    for k in ("STACK_MTLS", "STACK_DEMO", "SYNAPSE_REQUIRE_INIT"):
        monkeypatch.delenv(k, raising=False)
    # doctor would otherwise read the real keychain and dial the live stack's ports on 127.0.0.1: neither belongs in a hermetic run
    monkeypatch.setattr(doctor, "fetch_cert", lambda *a, **k: (_ for _ in ()).throw(OSError("no network in tests")))
    ctx = Ctx(Paths.from_env(), real_runner, lambda: datetime.now(timezone.utc), io.StringIO(), io.StringIO(), False, platform="linux")
    return ctx, root, pki


def run(ctx, *argv):
    ctx.out.truncate(0), ctx.out.seek(0), ctx.err.truncate(0), ctx.err.seek(0)
    rc = cli.main(list(argv), ctx)
    return rc, ctx.out.getvalue() + ctx.err.getvalue()


def leaf_not_after(pki):
    crt = next((pki / "live").glob("*/tls.crt"))
    return x509.load_pem_x509_certificate(crt.read_bytes()).not_valid_after_utc


def secret_values(root):
    """Every non-empty value in .env plus the content of every file under .secrets and results/stack tokens."""
    vals = set()
    for line in (root / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            v = line.split("=", 1)[1].strip()
            if len(v) >= 8:
                vals.add(v)
    for p in [*(root / ".secrets").rglob("*"), *(root / "results/stack").glob("*token*")]:
        if p.is_file():
            vals.update(t for t in p.read_text(errors="ignore").split() if len(t) >= 8)
    return vals


@pytest.mark.slow  # runs the setup CLI end to end with real certificates
def test_init_doctor_rotate_leaf_doctor_in_a_temp_dir(tmp_path, monkeypatch):
    before = fingerprint()
    ctx, root, pki = e2e_world(tmp_path, monkeypatch)
    outputs = []

    rc, out = run(ctx, "init", "--leaf-hours", "336")
    outputs.append(out)
    assert rc == 0, out
    assert (pki / "ca/ca.key").is_file() and (pki / "leaf_hours").is_file()
    values = secret_values(root)
    assert values
    first = leaf_not_after(pki)

    rc, out = run(ctx, "doctor", "--json")
    outputs.append(out)
    assert rc == 0, out
    status = {c["id"]: c["status"] for c in json.loads(out)["checks"]}
    assert status["pki.leaf_hours"] == "ok" and status["env.keys"] == "ok", status

    rc, out = run(ctx, "rotate", "leaf")
    outputs.append(out)
    assert rc == 3, out
    assert leaf_not_after(pki) == first

    time.sleep(1.1)  # x509 times have one-second resolution
    rc, out = run(ctx, "rotate", "leaf", "--yes")
    outputs.append(out)
    assert rc == 0, out
    assert leaf_not_after(pki) > first

    rc, out = run(ctx, "doctor")
    outputs.append(out)
    assert rc == 0, out

    assert_no_leak("\n".join(outputs), values)
    assert fingerprint() == before


def test_init_recovers_from_a_half_built_pki(tmp_path, monkeypatch):
    before = fingerprint()
    ctx, root, pki = e2e_world(tmp_path, monkeypatch)
    (pki / "ca").mkdir(parents=True)  # empty ca dir, no key
    (pki / "live").mkdir()
    (pki / "live" / "stray.tmp").write_text("partial")
    rc, out = run(ctx, "init")
    assert rc == 0, out
    assert (pki / "ca/ca.key").is_file() and (pki / "ca/ca.crt").is_file()
    assert list((pki / "live").glob("*/tls.crt"))
    rc, out = run(ctx, "doctor")
    assert rc == 0, out
    assert fingerprint() == before
