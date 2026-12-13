"""Before `scripts/stack.sh up`: can this machine start the stack? Read-only. One line per failed check, with the fix command."""
import json
import math
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from synapse.setup import compose, doctor
from synapse.setup.ctx import Ctx, RunResult
from synapse.setup.doctor import Check
from synapse.setup.paths import Paths

# shortcut: floors, not measured (images, models and first-run volumes); raise them once a first run is timed
MIN_VM_DISK_GIB = 40
MIN_HOST_FREE_GIB = 10
DISK_BASIS = "an estimate: the repo records no image or volume sizes"
WHISPER_PORT = 8711
MLX_TTS_PORT = 8713
REMEMBERED = ("STACK_MCP", "STACK_QUIC", "SYNAPSE_MODEL_PROFILE")


def add_parser(sub) -> None:
    p = sub.add_parser("preflight", help="check this machine can start the stack (podman, VM size and mounts, ports, files); exit 1 on a failed check")
    p.set_defaults(run=run)


def _run(ctx: Ctx, argv: list[str], **kw) -> RunResult:
    try:
        return ctx.run(argv, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        return RunResult(127 if isinstance(e, FileNotFoundError) else 1, str(e))


def choices(paths: Paths, env: Mapping[str, str]) -> dict[str, bool]:
    """The stack.sh choices that change the compose files. Like stack.sh, an unset STACK_MCP, STACK_QUIC or model profile is read from its remembered choice."""
    def val(name: str) -> str | None:
        if name in env:
            return env[name]
        try:
            return (paths.out_dir / f"choice.{name}").read_text().strip() if name in REMEMBERED else None
        except OSError:
            return None
    mtls = val("STACK_MTLS") == "1"
    quic = val("STACK_QUIC")
    return {"mtls": mtls, "demo": val("STACK_DEMO") == "1", "console_tls": val("STACK_CONSOLE_TLS") == "1", "tts_mlx": val("STACK_TTS_MLX") == "1",
            "mcp": val("STACK_MCP") == "1", "quic": mtls and quic == "1",  # QUIC is opt in, and stack.sh refuses it without mTLS
            "local": val("SYNAPSE_MODEL_PROFILE") == "local", "pg": val("STORE_BACKEND") == "postgres"}


def sizing(services: dict[str, dict], env: Mapping[str, str]) -> tuple[int, int]:
    """(memory MiB, cpus): memory is the sum of the compose mem_limit of every service times its replicas, since memory cannot be shared.
    CPUs are the largest single cpus limit: limits cap one service and the VM time-slices them."""
    mem, cpus = 0, 1.0
    for s in services.values():
        mem += compose.mem_mib(s.get("mem_limit", 0)) * int(s.get("replicas", 1))
        c = compose.expand(str(s.get("cpus", 0)), env)
        cpus = max(cpus, float(c)) if c and re.fullmatch(r"[\d.]+", c) else cpus
    return mem, math.ceil(cpus)


def ports(services: dict[str, dict], on: Mapping[str, bool]) -> list[tuple[int, str]]:
    found = {(WHISPER_PORT, "tcp")}
    if on["tts_mlx"]:
        found.add((MLX_TTS_PORT, "tcp"))
    for s in services.values():
        for spec in s["ports"]:
            m = re.fullmatch(r"(?:[\d.]+:)?(\d+):\d+(?:/(tcp|udp))?", str(spec))
            if m:
                found.add((int(m[1]), m[2] or "tcp"))
    return sorted(found)


def machine_checks(ctx: Ctx, need_mem: int, need_cpus: int, sources: list, root_dir) -> list[Check]:
    if ctx.platform != "darwin":
        return []  # no Podman VM off macOS
    r = _run(ctx, ["podman", "machine", "inspect"])
    try:
        m = json.loads(r.stdout)[0] if r.rc == 0 else None
    except (ValueError, IndexError):
        m = None
    if not m:
        return [Check("machine.exists", "fail", "no Podman machine", "podman machine init && podman machine start")]
    if m.get("State") != "running":
        return [Check("machine.running", "fail", f"the Podman machine is {m.get('State')}", "podman machine start")]
    res = m.get("Resources", {})
    out = [Check("machine.running", "ok", "running")]
    if res.get("CPUs", 0) < need_cpus:
        out.append(Check("machine.cpus", "fail", f"{res.get('CPUs')} CPUs, the stack needs {need_cpus}", f"podman machine stop; podman machine set --cpus {need_cpus}"))
    if res.get("Memory", 0) < need_mem:
        out.append(Check("machine.memory", "fail", f"{res.get('Memory')} MiB, the stack needs {need_mem}", f"podman machine stop; podman machine set --memory {need_mem}"))
    if res.get("DiskSize", 0) < MIN_VM_DISK_GIB:
        out.append(Check("machine.disk", "fail", f"{res.get('DiskSize')} GiB VM disk, under the {MIN_VM_DISK_GIB} GiB minimum ({DISK_BASIS})", f"podman machine stop; podman machine set --disk-size {MIN_VM_DISK_GIB}"))
    try:  # inspect does not list the mounts: they are in the machine's own config file, next to which it names its folder
        cfg = json.loads((Path(m["ConfigDir"]["Path"]) / f"{m['Name']}.json").read_text())
        mounted = [os.path.normpath(x["Source"]) for x in cfg["Mounts"]]
    except (OSError, ValueError, KeyError):
        return out + [Check("machine.mounts", "warn", "cannot read the machine's mount list, so the mounts are not checked")]
    root = os.path.realpath(root_dir)
    missing = [os.path.realpath(src) for src in sources]
    missing = sorted({p for p in missing if not any(p == s or p.startswith(s + os.sep) for s in mounted)})
    if missing:
        # one mount of the repo covers every path under it; list the folders outside it separately
        inside = [p for p in missing if p == root or p.startswith(root + os.sep)]
        need = ([root] if inside else []) + [p for p in missing if p not in inside]
        out.append(Check("machine.mounts", "fail", f"{len(missing)} compose host paths are not under a VM mount (first: {missing[0]})",
                         f"add {', '.join(need)} to the machine's mounts (VM stopped), then podman machine start"))
    return out


def port_checks(ctx: Ctx, wanted: list[tuple[int, str]]) -> list[Check]:
    names = _run(ctx, ["podman", "ps", "--format", "{{.Names}}"])
    if re.search(r"^synapse-", names.stdout, re.M):
        return [Check("ports", "ok", "the stack is already running; ports not checked")]
    own = ctx.paths.out_dir / "stt.pid"
    out = []
    for port, proto in wanted:
        if port == WHISPER_PORT and own.exists():
            ps = _run(ctx, ["ps", "-p", own.read_text().strip(), "-o", "command="])
            if ps.rc == 0 and re.search(r"mlx_audio[.]server|synapse[.]tls[.]serve_stt", ps.stdout):
                continue
        arg = ["-iUDP:%d" % port] if proto == "udp" else ["-iTCP:%d" % port, "-sTCP:LISTEN"]
        r = _run(ctx, ["lsof", "-nP", *arg, "-t"])
        if r.rc == 127:
            return [Check("ports", "warn", "lsof not found, ports not checked")]
        if r.rc == 0:
            out.append(Check("ports", "fail", f"port {port}/{proto} is in use", f"lsof -nP -i{proto.upper()}:{port}   (free it, or scripts/stack.sh down if it is this stack)"))
    return out


def file_checks(ctx: Ctx, env: Mapping[str, str], on: Mapping[str, bool]) -> list[Check]:
    out = [c for c in doctor.run_checks(ctx, brief=True) if c.status != "ok"]
    if not on["local"] and (c := doctor.ant_login(ctx)).status != "ok":
        out.append(Check(c.id, "fail", c.detail, "ant auth login   (or SYNAPSE_MODEL_PROFILE=local)"))
    py = ctx.paths.root / ".venv/bin/python"
    r = _run(ctx, [str(py if py.exists() else sys.executable), str(ctx.paths.root / "scripts/verify_manifest.py"), "files", "--strict"])
    if r.rc != 0:
        out.append(Check("models", "fail", (r.stdout.strip().splitlines() or ["model files missing"])[-1], ".venv/bin/python scripts/fetch_models.py"))
    corpus = env.get("KNOWLEDGE_CORPUS_DIR") or str(ctx.paths.out_dir / "knowledge/docs")
    if not any(f.endswith(".md") for f in (os.listdir(corpus) if os.path.isdir(corpus) else [])):
        out.append(Check("knowledge.corpus", "fail", f"no documents in {corpus}", "scripts/seed knowledge"))
    sdk = Path(env.get("SDK_DIST") or ctx.paths.root / "vendor/client-sdk-js/dist")
    if on["quic"] and not (sdk / "livekit-client.esm.mjs").is_file():
        out.append(Check("quic.forks", "fail", f"STACK_QUIC=1 needs the forked client SDK at {sdk} and the fork LiveKit image (docs/ref-quic-mode.md)",
                         "scripts/fetch_forks.sh && STACK_QUIC=1 scripts/build_images.sh   (or STACK_QUIC=0)"))
    return out


def run(args, ctx: Ctx, env: Mapping[str, str] | None = None) -> int:
    env = {**os.environ, "HOME": str(os.path.expanduser("~"))} if env is None else env
    on = choices(ctx.paths, env)
    files = compose.stack_files(ctx.paths.root, on)
    profiles = {"callstate-pg"} if on["pg"] else set()
    svcs = compose.active(compose.merged_services(files), profiles)
    mem, cpus = sizing(svcs, env)
    disk = shutil.disk_usage(ctx.paths.root).free // 2**30
    print(f"the stack needs: {mem} MiB memory (sum of compose mem_limit), {cpus} CPUs, {MIN_VM_DISK_GIB} GiB VM disk minimum, {MIN_HOST_FREE_GIB} GiB free on this disk minimum ({DISK_BASIS})", file=ctx.out)
    checks: list[Check] = []
    if _run(ctx, ["podman", "--version"]).rc != 0:
        checks.append(Check("podman", "fail", "podman is not installed", "brew install podman"))
    else:
        checks += machine_checks(ctx, mem, cpus, compose.host_sources(svcs, ctx.paths.root / "deploy", env), ctx.paths.root)
        checks += port_checks(ctx, ports(svcs, on))
    if disk < MIN_HOST_FREE_GIB:
        checks.append(Check("disk", "fail", f"{disk} GiB free on this disk, under the {MIN_HOST_FREE_GIB} GiB minimum ({DISK_BASIS})", "free some disk space"))
    checks += file_checks(ctx, env, on)
    failed = [c for c in checks if c.status == "fail"]
    for c in checks:
        if c.status in ("fail", "warn"):
            print(f"{c.status.upper()} {c.id}: {c.detail}" + (f" -- fix: {c.hint}" if c.hint else ""), file=ctx.err if c.status == "fail" else ctx.out)
    print(f"preflight {'failed: ' + str(len(failed)) + ' check(s)' if failed else 'ok'}", file=ctx.err if failed else ctx.out)
    return 1 if failed else 0
