"""Resource sampler for a load step: host swap and load, RSS of the host speech servers, `podman stats` per stack container
and job processes per agent replica, every ~2 s in a thread (podman calls block; the callers run in other processes).
Read-only: it never starts, stops or changes a container."""
import json
import os
import re
import subprocess
import threading
import time

HOST_PROCS = {"stt_server": "synapse.tls.serve_stt", "tts_server": "synapse.tls.serve_tts"}  # Whisper, MLX speech
UNITS = {"b": 1e-6, "kb": 1e-3, "kib": 1.024e-3, "mb": 1, "mib": 1.048576, "gb": 1e3, "gib": 1073.741824}


def swap_gb(text):
    """`sysctl vm.swapusage` -> used GB."""
    m = re.search(r"used = ([0-9.]+)M", text)
    return round(float(m.group(1)) / 1024, 2) if m else None


def mb(s):
    """'812.2MB' -> 812.2 (MB)."""
    m = re.fullmatch(r"\s*([0-9.]+)\s*([a-zA-Z]+)\s*", s or "")
    return round(float(m.group(1)) * UNITS[m.group(2).lower()], 1) if m and m.group(2).lower() in UNITS else None


def seconds(d):
    """Go duration '22m56.57s' -> seconds."""
    scale = {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9}
    return sum(float(v) * scale[u] for v, u in re.findall(r"([0-9.]+)(h|ms|us|µs|ns|m|s)", d or ""))


def parse_stats(text, prefix):
    """`podman stats --no-stream --format json` -> {short name: {cpu_s, mem_mb, pids}} for containers named prefix-*.
    Its cpu_percent is an average since the container started, so CPU comes from cpu_time deltas (cpu_rates)."""
    out = {}
    for c in json.loads(text or "[]"):
        if c.get("name", "").startswith(prefix + "-"):
            out[c["name"][len(prefix) + 1:]] = {"cpu_s": seconds(c.get("cpu_time")), "mem_mb": mb(str(c.get("mem_usage", "")).split("/")[0]),
                         "pids": int(c["pids"]) if str(c.get("pids", "")).isdigit() else None}
    return out


def cpu_rates(prev, cur):
    """Sets cpu_pct (100 = one core) on cur's containers from the cpu_time used since prev."""
    dt = cur["t"] - prev["t"]
    for n, c in cur["containers"].items():
        if dt > 0 and n in prev["containers"]:
            c["cpu_pct"] = round(100 * (c["cpu_s"] - prev["containers"][n]["cpu_s"]) / dt, 1)


def job_procs(top_text):
    """`podman top <agent> pid,args` -> job processes: the forkserver's children share its command line, minus the forkserver."""
    return max(0, sum("multiprocessing.forkserver" in l for l in top_text.splitlines()) - 1)


def host_rss(ps_text):
    """`ps -axo rss,args` -> {name: RSS MB} of the host speech servers."""
    out = {}
    for line in ps_text.splitlines()[1:]:
        rss, _, args = line.strip().partition(" ")
        for k, pat in HOST_PROCS.items():
            if pat in args and rss.isdigit():
                out[k] = round(out.get(k, 0) + int(rss) / 1024, 1)
    return out


def flatten(sample):
    """One sample -> {series: number} for peaks and the timeline."""
    f = {"swap_gb": sample.get("swap_gb"), "load1": sample.get("load1")}
    f.update({f"{k}_rss_mb": v for k, v in sample.get("host", {}).items()})
    for n, c in sample.get("containers", {}).items():
        f[f"{n}.cpu_pct"], f[f"{n}.mem_mb"] = c.get("cpu_pct"), c["mem_mb"]
    f.update({f"{n}.jobs": v for n, v in sample.get("jobs", {}).items()})
    return {k: v for k, v in f.items() if isinstance(v, (int, float))}


def peaks(samples, t0):
    """{series: {peak, at}}: each series' max over the step and when (s after t0), to see which component saturates first."""
    out = {}
    for s in samples:
        for k, v in flatten(s).items():
            if k not in out or v > out[k]["peak"]:
                out[k] = {"peak": v, "at": round(s["t"] - t0, 1)}
    return dict(sorted(out.items()))


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def sample(prefix):
    agents = [n for n in _run(["podman", "ps", "--format", "{{.Names}}"]).split() if n.startswith(prefix + "-agent")]
    return {"t": time.time(), "swap_gb": swap_gb(_run(["sysctl", "vm.swapusage"])), "load1": round(os.getloadavg()[0], 2),
            "host": host_rss(_run(["ps", "-axo", "rss,args"])),
            "containers": parse_stats(_run(["podman", "stats", "--no-stream", "--format", "json"]), prefix),
            "jobs": {a.removeprefix(prefix + "-"): job_procs(_run(["podman", "top", a, "pid,args"])) for a in agents}}


class Sampler(threading.Thread):
    """Samples until stop(); `latest` is the newest sample (the guard reads its swap). The real interval is logged per sample."""

    def __init__(self, prefix="synapse", every=2.0):
        super().__init__(daemon=True)
        self.prefix, self.every, self.samples, self.latest, self._stop = prefix, every, [], None, threading.Event()

    def run(self):
        while not self._stop.is_set():
            t = time.time()
            cur = sample(self.prefix)
            cur["took_s"] = round(time.time() - t, 2)
            if self.samples:
                cpu_rates(self.samples[-1], cur)
            self.samples.append(cur)
            self.latest = cur
            self._stop.wait(max(0.0, self.every - (time.time() - t)))

    def stop(self):
        self._stop.set()
        self.join(timeout=15)
