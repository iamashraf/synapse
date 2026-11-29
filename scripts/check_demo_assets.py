"""Fail if git tracks big or video/audio demo files. Run by hand: python3 scripts/check_demo_assets.py

Limits: 300 KB per file under demos and e2e/demo, 3 MB total under demos, 1 MB per file anywhere.
Videos, audio and archives are banned there, except one combined demos/<id>/*-demo.mp4 per demo, capped by MP4_CAP (the only cap table; others DEFAULT_CAP).
Each tracked demo MP4 must carry the narration lock's audio (demos/narration.lock.json "encode": codec, the mux's encode tag, bitrate ceiling; ffprobe) at the lock's
integrated loudness +/- 0.5 LU (ffmpeg ebur128). Either check is skipped, with a note, when its tool is not installed.
A demo's text files are narration.json, README.md and GUIDE.md (the steps to redo it by hand); the 300 KB limit applies. The only exception is
e2e/demo/wav/*.wav, tiny caller fixtures for the voice specs.
Repo-wide allowlist (path -> reason): empty, nothing tracked is over 1 MB.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW_BIG: dict[str, str] = {}
BANNED = (".webm", ".mp4", ".mov", ".wav", ".mp3", ".zip")
DEMO = ("demos/", "e2e/demo/")
DEMO_MP4 = re.compile(r"demos/[^/]+/[^/]+-demo\.mp4")
# demo folder -> cap in bytes, sized for Opus 64k audio plus the video at crf 30 / fps 10 (a demo whose spec runs longer gets its own row)
DEFAULT_CAP = 4_000_000
MP4_CAP: dict[str, int] = {
    "a-person-takes-over": 2_500_000,
    "build-and-publish-a-flow": 5_000_000,
    "chat-becomes-a-call": 4_000_000,
    "supervisor-shift": 4_000_000,
    "transfer-and-coach": 4_000_000,
    "two-people-per-tool": 2_500_000,
}
LOCK = ROOT / "demos" / "narration.lock.json"
LU_TOL = 0.5
BITRATE_MAX = 1.15  # Opus is VBR: the average falls far under its target in quiet stretches (14 kb/s measured on a mostly silent 64k mix), so only
# the ceiling is read from the file; the target itself is in the comment tag the mux writes (encodeTag in e2e/demo/narration-lock.mjs)
FFPROBE_CODEC = {"libopus": "opus", "aac": "aac"}


def problems(files: list[tuple[str, int]]) -> list[str]:
    out, total, mp4s = [], 0, {}
    for path, size in files:
        if DEMO_MP4.fullmatch(path):
            mp4s.setdefault(path.split("/")[1], []).append(path)
            cap = MP4_CAP.get(path.split("/")[1], DEFAULT_CAP)
            if size > cap:
                out.append(f"{path}: {size} bytes, demo video over {cap / 1_000_000:g} MB")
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


def bits(rate: str) -> int:
    return int(float(rate.rstrip("kK")) * 1000) if rate[-1] in "kK" else int(rate)


def encode_tag(e: dict) -> str:
    """The MP4 comment the mux writes for an encode profile (same as encodeTag in e2e/demo/narration-lock.mjs)."""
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


def media_problems(paths: list[str], lock: dict, probe=probe_audio, loud=loudness, have=shutil.which) -> tuple[list[str], list[str]]:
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
                out.append(f"{p}: encode tag {tag!r}, the narration lock wants {encode_tag(enc)!r} (mux it with scripts/demo_narrated_mux.mjs)")
            elif br > BITRATE_MAX * rate:
                out.append(f"{p}: audio {br // 1000} kb/s, over the narration lock's {enc['bitrate']}")
        if have("ffmpeg"):
            i = loud(ROOT / p)
            if abs(i - target) > LU_TOL:
                out.append(f"{p}: {i:.1f} LUFS, the narration lock wants {target} +/- {LU_TOL} LU")
    return out, notes


def tracked() -> list[tuple[str, int]]:
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    return [(n, (ROOT / n).stat().st_size) for n in names if n and (ROOT / n).is_file()]


if __name__ == "__main__":
    files = tracked()
    media, notes = media_problems([p for p, _ in files], json.loads(LOCK.read_text()))
    ps = problems(files) + media
    print("\n".join(notes + ps) or "ok")
    sys.exit(1 if ps else 0)
