"""Fail if git tracks big or video/audio demo files. Run by hand: python3 scripts/check_demo_assets.py

Limits: 300 KB per file under demos and e2e/demo, 3 MB total under demos, 1 MB per file anywhere.
Videos, audio and archives are banned there, except one combined demos/<id>/*-demo.mp4 per demo, at most 4 MB unless MP4_CAP names another cap (build-and-publish-a-flow: 4 MB, a 3:07 take of 3.0 MB; two-people-per-tool: 2 MB, a 1:32 take of 1.4 MB; supervisor-shift: 3 MB, a 2:38 take of 2.2 MB; a-person-takes-over: 2 MB, a 1:49 take of 1.2 MB; chat-becomes-a-call: 3 MB, a 3:12 take of 1.9 MB; transfer-and-coach: 3 MB, a 2:56 take of 1.8 MB). A demo's text files are narration.json, README.md and GUIDE.md (the steps to redo it by hand); the 300 KB limit applies. The only exception is e2e/demo/wav/*.wav, tiny caller fixtures for the voice specs.
demos/index.html (the file:// demo player) must be rebuilt when demos/*/ or demos/player/ source changes: player_stale().
Repo-wide allowlist (path -> reason): empty, nothing tracked is over 1 MB.
"""
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW_BIG: dict[str, str] = {}
BANNED = (".webm", ".mp4", ".mov", ".wav", ".mp3", ".zip")
DEMO = ("demos/", "e2e/demo/")
DEMO_MP4 = re.compile(r"demos/[^/]+/[^/]+-demo\.mp4")
MP4_CAP: dict[str, int] = {"build-and-publish-a-flow": 4_000_000, "two-people-per-tool": 2_000_000, "supervisor-shift": 3_000_000, "a-person-takes-over": 2_000_000, "chat-becomes-a-call": 3_000_000, "transfer-and-coach": 3_000_000}  # demo folder -> cap in bytes; default 4 MB


def problems(files: list[tuple[str, int]]) -> list[str]:
    out, total, mp4s = [], 0, {}
    for path, size in files:
        if DEMO_MP4.fullmatch(path):
            mp4s.setdefault(path.split("/")[1], []).append(path)
            cap = MP4_CAP.get(path.split("/")[1], 4_000_000)
            if size > cap:
                out.append(f"{path}: {size} bytes, demo video over {cap // 1_000_000} MB")
            continue
        if path.startswith("demos/"):
            total += size
        if path.startswith(DEMO):
            if path.lower().endswith(BANNED) and not (path.startswith("e2e/demo/wav/") and path.endswith(".wav")):
                out.append(f"{path}: video/audio/archive is not committed")
            if size > 300_000:
                out.append(f"{path}: {size} bytes, over 300 KB")
        elif size > 1_000_000 and path not in ALLOW_BIG:
            out.append(f"{path}: {size} bytes, over 1 MB and not in ALLOW_BIG")
    for d, ps in mp4s.items():
        if len(ps) > 1:
            out.append(f"demos/{d}: more than one demo video")
    if total > 3_000_000:
        out.append(f"demos total {total} bytes, over 3 MB")
    return out


def tracked() -> list[tuple[str, int]]:
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    return [(n, (ROOT / n).stat().st_size) for n in names if n and (ROOT / n).is_file()]


PLAYER_SKIP = {"player", "xx-template"}
STALE = "demos/index.html is stale"


def _hash_files(files: list[Path], root: Path) -> str:
    """Same as demos/player/scripts/fingerprint.ts hashFiles: sha256 over '<path> <sha256>\\n' lines."""
    h = hashlib.sha256()
    for f in files:
        h.update(f"{f.relative_to(root).as_posix()} {hashlib.sha256(f.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def _player_inputs(demos: Path) -> list[Path]:
    out = [demos / "demo.md"]
    for d in sorted(p.name for p in demos.iterdir() if p.is_dir()):
        if d in PLAYER_SKIP or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", d) or not (demos / d / "README.md").is_file():
            continue
        out += [p for p in (demos / d / n for n in ("README.md", "GUIDE.md", "narration.json", f"{d}-demo.mp4")) if p.is_file()]
    return out


def _player_source(player: Path) -> list[Path]:
    def walk(d: Path) -> list[Path]:
        out: list[Path] = []
        for p in sorted(d.iterdir(), key=lambda p: p.name):
            if p.is_dir():
                out += walk(p)
            elif p.is_file() and not re.search(r"\.test\.tsx?$", p.name):
                out.append(p)
        return out
    return walk(player / "src") + walk(player / "scripts") + [player / "vite.config.ts", player / "package-lock.json"]


def player_stale(root: Path = ROOT) -> list[str]:
    """The committed demos/index.html must be built from the current demos/*/ files and player source."""
    demos = root / "demos"
    player = demos / "player"
    try:
        manifest = (player / "assets/manifest.js").read_text()
        app = (player / "assets/app.js").read_text()
    except FileNotFoundError as e:
        return [f"{STALE}: {e.filename} is missing. Run npm ci && npm run player:build in demos/player"]
    out = []
    m = re.search(r'"inputs": "([0-9a-f]{64})"', manifest)
    if not m or m.group(1) != _hash_files(_player_inputs(demos), root):
        out.append(f"{STALE}: demos/*/ README, GUIDE, narration or video changed. Run node demos/player/scripts/build-manifest.ts (no npm needed)")
    s = re.match(r"/\* demo-player source sha256:([0-9a-f]{64}) \*/", app)
    if not s or s.group(1) != _hash_files(_player_source(player), root):
        out.append(f"{STALE}: the player's source changed. Run npm ci && npm run player:build in demos/player")
    return out


if __name__ == "__main__":
    ps = problems(tracked()) + player_stale()
    print("\n".join(ps) or "ok")
    sys.exit(1 if ps else 0)
