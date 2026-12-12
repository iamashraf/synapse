"""Fail if git tracks demo production material, big files or media outside the demo videos. Run by hand: python3 scripts/check_demo_assets.py

demos/ holds only the player (demos/index.html, demos/player/) and the approved videos, demos/<name>.mp4 (lowercase words and dashes).
Everything used to make the videos (specs, narration, guides, mux tooling) lives outside the repo; a tracked demos/ file of any other kind,
or anything under e2e/demo/, is a problem.
Limits: 300 KB per file under demos/ (videos aside), 3 MB total for them, 1 MB per file anywhere. Video, audio and archives are banned under demos/
except the demo videos, each capped by MP4_CAP (keyed by file name) or DEFAULT_CAP.
Each tracked demo MP4 must carry the narration audio (LOCK, the parts of the narration lock this check reads: codec, the mux's encode tag,
bitrate ceiling; ffprobe) at the lock's integrated loudness +/- 0.5 LU and a true peak at or under the lock's TP + 0.5 dB, measured after the encode
(ffmpeg ebur128 peak=true). Either check is skipped, with a note, when its tool is not installed.
demos/index.html (the file:// demo player) must be rebuilt when a demo video or the player source changes: player_stale().
Repo-wide allowlist (path -> reason): empty, nothing tracked is over 1 MB.
"""
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW_BIG: dict[str, str] = {}
BANNED = (".webm", ".mp4", ".mov", ".wav", ".mp3", ".zip")
DEMO_MP4 = re.compile(r"demos/[a-z0-9][a-z0-9-]*\.mp4")
PLAYER = ("demos/index.html", "demos/player/")
# video file name -> cap in bytes, sized for Opus 64k audio plus the video at crf 30 / fps 10 (a video that runs longer than about 3 minutes gets its own row)
DEFAULT_CAP = 4_000_000
MP4_CAP: dict[str, int] = {}
# The parts of the narration lock (demos/narration.lock.json in the demo sources, outside the repo) that media_problems reads.
# Change them together with the lock; the demo sources' tests compare the two.
LOCK = {
    "loudness": {"I": -16, "TP": -2},
    "encode": {"codec": "libopus", "bitrate": "64k", "application": "audio", "rate": 48000, "channels": 1},
}
LU_TOL = 0.5
TP_SLACK = 0.5  # dB over the lock's true peak the Opus encode may add (the mux re-encodes lower until the file is inside it)
BITRATE_MAX = 1.15  # Opus is VBR: the average falls far under its target in quiet stretches (14 kb/s measured on a mostly silent 64k mix), so only
# the ceiling is read from the file; the target itself is in the comment tag the mux writes (encodeTag in the demo sources' narration-lock.mjs)
FFPROBE_CODEC = {"libopus": "opus", "aac": "aac"}


def problems(files: list[tuple[str, int]]) -> list[str]:
    out, total = [], 0
    for path, size in files:
        if DEMO_MP4.fullmatch(path):
            cap = MP4_CAP.get(path.split("/")[1], DEFAULT_CAP)
            if size > cap:
                out.append(f"{path}: {size} bytes, demo video over {cap / 1_000_000:g} MB")
            continue
        if path.startswith("e2e/demo/") or (path.startswith("demos/") and not path.startswith(PLAYER)):
            out.append(f"{path}: demo production material stays outside the repo; demos/ holds only the player and demos/<name>.mp4")
            continue
        if path.startswith("demos/"):
            total += size
            if path.lower().endswith(BANNED):
                out.append(f"{path}: video/audio/archive is not committed")
            if size > 300_000:
                out.append(f"{path}: {size} bytes, over 300 KB")
        elif size > 1_000_000 and path not in ALLOW_BIG:
            out.append(f"{path}: {size} bytes, over 1 MB and not in ALLOW_BIG")
    if total > 3_000_000:
        out.append(f"demos total {total} bytes, over 3 MB")
    return out


def bits(rate: str) -> int:
    return int(float(rate.rstrip("kK")) * 1000) if rate[-1] in "kK" else int(rate)


def encode_tag(e: dict) -> str:
    """The MP4 comment the mux writes for an encode profile (same as encodeTag in the demo sources' narration-lock.mjs)."""
    return " ".join(["narration-lock encode", e["codec"], e["bitrate"], e.get("application", "-"), str(e["rate"]), str(e["channels"])])


def probe_audio(path: Path) -> tuple[str, int, str]:
    """(codec, bit rate, comment tag) of the first audio stream and the file, by ffprobe."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name,bit_rate:format_tags=comment", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    j = json.loads(r.stdout)
    s = j["streams"][0]
    return s["codec_name"], int(s.get("bit_rate") or 0), j.get("format", {}).get("tags", {}).get("comment", "")


def loudness(path: Path) -> float:
    """Integrated loudness (LUFS) by ffmpeg ebur128."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0", "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True)
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr[r.stderr.rfind("Summary:"):])[0])


def true_peak(path: Path) -> float:
    """True peak (dBTP) of the decoded audio by ffmpeg ebur128 peak=true: measured on the final file, after the lossy encode."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True)
    return float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", r.stderr[r.stderr.rfind("Summary:"):])[0])


def media_problems(paths: list[str], lock: dict = LOCK, probe=probe_audio, loud=loudness, have=shutil.which, peak=true_peak) -> tuple[list[str], list[str]]:
    """(problems, notes) for the tracked demo MP4s: the lock's codec and bitrate, the lock's loudness. A missing tool is a note, not a problem."""
    out, notes = [], []
    mp4s = [p for p in paths if DEMO_MP4.fullmatch(p)]
    if not mp4s:
        return out, notes
    enc, target = lock["encode"], lock["loudness"]["I"]
    want, rate = FFPROBE_CODEC.get(enc["codec"], enc["codec"]), bits(enc["bitrate"])
    if not have("ffprobe"):
        notes.append("ffprobe not installed: demo MP4 codec/bitrate check skipped")
    if not have("ffmpeg"):
        notes.append("ffmpeg not installed: demo MP4 loudness check skipped")
    for p in mp4s:
        if have("ffprobe"):
            codec, br, tag = probe(ROOT / p)
            if codec != want:
                out.append(f"{p}: audio {codec}, the narration lock wants {want}")
            elif tag != encode_tag(enc):
                out.append(f"{p}: encode tag {tag!r}, the narration lock wants {encode_tag(enc)!r} (mux it with the narrated mux in the demo sources)")
            elif br > BITRATE_MAX * rate:
                out.append(f"{p}: audio {br // 1000} kb/s, over the narration lock's {enc['bitrate']}")
        if have("ffmpeg"):
            i = loud(ROOT / p)
            if abs(i - target) > LU_TOL:
                out.append(f"{p}: {i:.1f} LUFS, the narration lock wants {target} +/- {LU_TOL} LU")
            tp = peak(ROOT / p)
            if tp > lock["loudness"]["TP"] + TP_SLACK:
                out.append(f"{p}: true peak {tp:.1f} dBTP, the narration lock wants {lock['loudness']['TP']} (+{TP_SLACK} dB after the encode): re-mux it with the narrated mux in the demo sources")
    return out, notes


def tracked() -> list[tuple[str, int]]:
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    return [(n, (ROOT / n).stat().st_size) for n in names if n and (ROOT / n).is_file()]


STALE = "demos/index.html is stale"


def _hash_files(files: list[Path], root: Path) -> str:
    """Same as demos/player/scripts/fingerprint.ts hashFiles: sha256 over '<path> <sha256>\\n' lines."""
    h = hashlib.sha256()
    for f in files:
        h.update(f"{f.relative_to(root).as_posix()} {hashlib.sha256(f.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def _player_inputs(demos: Path) -> list[Path]:
    """Same as fingerprint.ts inputFiles: demos/<name>.mp4, sorted by name."""
    return sorted((p for p in demos.iterdir() if p.is_file() and re.fullmatch(r"[a-z0-9][a-z0-9-]*\.mp4", p.name)), key=lambda p: p.name)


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
    """The committed demos/index.html must be built from the current demos/*.mp4 and player source."""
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
        out.append(f"{STALE}: a demos/*.mp4 video changed. Run node demos/player/scripts/build-manifest.ts (no npm needed)")
    s = re.match(r"/\* demo-player source sha256:([0-9a-f]{64}) \*/", app)
    if not s or s.group(1) != _hash_files(_player_source(player), root):
        out.append(f"{STALE}: the player's source changed. Run npm ci && npm run player:build in demos/player")
    return out


if __name__ == "__main__":
    files = tracked()
    media, notes = media_problems([p for p, _ in files])
    ps = problems(files) + media + player_stale()
    print("\n".join(notes + ps) or "ok")
    sys.exit(1 if ps else 0)
