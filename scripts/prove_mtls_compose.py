"""On-demand live proof of the compose mTLS wiring. Starts ONLY project synapse-mtls-test (deploy/compose.mtls-proof.yaml, host ports
127.0.0.1:18803 and 18801, a scratch PKI in a temp folder) and tears down only that project. Never touches project `synapse`.

    .venv/bin/python scripts/prove_mtls_compose.py        (needs podman and localhost/synapse-app:latest; run time about a minute)
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = "synapse-mtls-test"
assert PROJECT != "synapse", "its down -v must never target the real stack"
PROOF = ROOT / "deploy" / "compose.mtls-proof.yaml"
PY = sys.executable
results: list[tuple[str, bool, str]] = []


def run(*cmd, env=None, timeout=240) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, env=env)


def pki(root: Path, *args):
    r = run(PY, ROOT / "scripts" / "pki.py", *args, env={**os.environ, "SYNAPSE_PKI_DIR": str(root)})
    if r.returncode:
        raise SystemExit(f"pki {args} failed: {r.stdout}{r.stderr}")


def probe(url: str, name: str, *extra: str) -> subprocess.CompletedProcess:
    return run(PY, "-m", "synapse.tls.probe", url, "--server-name", name, *extra, env={**os.environ, "PYTHONPATH": str(ROOT)})


def check(label: str, ok: bool, detail: str) -> None:
    results.append((label, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {label}  [{detail.strip()[:160]}]")


def compose(pki_dir: Path, *args, timeout=240):
    return run("podman", "compose", "-p", PROJECT, "-f", PROOF, *args, env={**os.environ, "SYNAPSE_PKI_DIR": str(pki_dir)}, timeout=timeout)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mtls-proof-"))
    good, evil = tmp / "pki", tmp / "evil"
    try:
        for root in (good, evil):
            pki(root, "init")
            pki(root, "renew")
        print(f"scratch PKI: {good} (a second, unrelated CA: {evil})")
        up = compose(good, "up", "-d", "--wait", "--wait-timeout", "120")
        print(f"compose up -p {PROJECT}: rc={up.returncode} {up.stderr.strip()[-300:] if up.returncode else ''}")
        if up.returncode:
            print(compose(good, "logs", "--no-color", "--tail", "30").stdout[-2000:])
            return 1
        ops = good / "live" / "ops-client"
        ca = ops / "ca.crt"
        url = "https://127.0.0.1:18803/healthz"
        # (a) a valid client certificate reaches the service
        r = probe(url, "callstate", "--client-dir", str(ops), "--ca", str(ca))
        check("a. valid ops client cert reaches callstate /healthz", r.returncode == 0, r.stdout + r.stderr)
        r = probe("https://127.0.0.1:18801/healthz", "memory", "--client-dir", str(ops), "--ca", str(ca))
        check("a. valid ops client cert reaches memory /healthz", r.returncode == 0, r.stdout + r.stderr)
        # service-to-service: memory's own client certificate, from inside the network, to callstate by service name
        r = compose(good, "exec", "-T", "memory", "python", "-m", "synapse.tls.probe", "https://callstate:8803/healthz", "--server-name", "callstate")
        check("a. memory -> callstate over mTLS inside the network", r.returncode == 0, r.stdout + r.stderr)
        # (b) no client certificate, a certificate from another CA, and a client that trusts another CA are all refused
        r = probe(url, "callstate", "--no-client-cert", "--ca", str(ca))
        check("b. no client certificate is refused", r.returncode != 0, r.stdout + r.stderr)
        r = probe(url, "callstate", "--client-dir", str(evil / "live" / "ops-client"), "--ca", str(ca))
        check("b. client certificate from another CA is refused", r.returncode != 0, r.stdout + r.stderr)
        r = probe(url, "callstate", "--client-dir", str(ops), "--ca", str(evil / "live" / "ops-client" / "ca.crt"))
        check("b. client that trusts another CA refuses the server", r.returncode != 0, r.stdout + r.stderr)
        # (c) plain http to the TLS port gets no 2xx
        c = run(PY, "-c", "import urllib.request,sys\ntry:\n r=urllib.request.urlopen('http://127.0.0.1:18803/healthz',timeout=5); print('status',r.status); sys.exit(0 if 200<=r.status<300 else 1)\nexcept Exception as e: print(type(e).__name__); sys.exit(1)")
        check("c. plain http to the TLS port is refused", c.returncode != 0, c.stdout + c.stderr)
        # (d) the container health checks (TLS probes) pass
        ps = run("podman", "ps", "--filter", f"label=com.docker.compose.project={PROJECT}", "--format", "{{.Names}} {{.Status}}")
        lines = ps.stdout.strip().splitlines()
        check("d. container health checks report healthy", len(lines) == 2 and all("(healthy)" in x for x in lines), "; ".join(lines))
    finally:
        down = compose(good, "down", "-v", "--remove-orphans")
        print(f"teardown {PROJECT}: rc={down.returncode}")
        left = run("podman", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}", "-q").stdout.split()
        check("teardown leaves no container of the test project", not left, str(left))
        shutil.rmtree(tmp, ignore_errors=True)
    bad = [x for x in results if not x[1]]
    print(f"{len(results) - len(bad)}/{len(results)} checks passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
