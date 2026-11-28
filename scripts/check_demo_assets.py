"""Fail if git tracks big or video/audio demo files. Run by hand: python3 scripts/check_demo_assets.py

Limits: 300 KB per file under demos and e2e/demo, 3 MB total under demos, 1 MB per file anywhere.
Videos, audio and archives are banned there, except one combined demos/<id>/*-demo.mp4 per demo, at most 4 MB (6 MB for j4, j5 and j7, 6.7, 5.4 and 5.3 minute demos kept whole). Text a demo adds is only narration.json and README.md, plus edl.json for h0 (an edit of the other demos); the 300 KB limit applies. The only exception is e2e/demo/wav/*.wav, tiny caller fixtures for the voice specs.
Repo-wide allowlist (path -> reason): empty, nothing tracked is over 1 MB.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW_BIG: dict[str, str] = {}
BANNED = (".webm", ".mp4", ".mov", ".wav", ".mp3", ".zip")
DEMO = ("demos/", "e2e/demo/")
DEMO_MP4 = re.compile(r"demos/[^/]+/[^/]+-demo\.mp4")
MP4_CAP = {"j4-supervisor-shift": 6_000_000, "j5-answers-from-documents": 6_000_000, "j7-build-and-publish-a-flow": 6_000_000}  # demo folder -> cap in bytes; default 4 MB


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


if __name__ == "__main__":
    ps = problems(tracked())
    print("\n".join(ps) or "ok")
    sys.exit(1 if ps else 0)
