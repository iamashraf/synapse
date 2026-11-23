"""Copy chosen demo screenshots into docs/demo/<demo-id>/, shrunk under 300 KB (macOS sips).

  demo_publish_shots.py demo-01 verified.png frozen.png   reads $DEMO_OUT/<demo-id>/ (default results/demo-out)
Only .png/.jpg shots are copied, at most 6 per demo. Videos and audio are refused. Prints file names and sizes only.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIMIT, MAX_SHOTS = 300_000, 6


def publish(demo: str, names: list[str]) -> list[Path]:
    src = Path(os.environ.get("DEMO_OUT", ROOT / "results/demo-out")) / demo
    dst = ROOT / "docs/demo" / demo
    if not names or len(names) > MAX_SHOTS:
        raise SystemExit(f"give 1 to {MAX_SHOTS} screenshot names")
    dst.mkdir(parents=True, exist_ok=True)
    out = []
    for n in names:
        if Path(n).name != n or Path(n).suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise SystemExit(f"{n}: only .png/.jpg screenshots, no videos or audio")
        to = dst / n
        shutil.copyfile(src / n, to)
        width = 1280
        while to.stat().st_size > LIMIT:
            if width < 320:
                raise SystemExit(f"{n}: cannot get under 300 KB")
            subprocess.run(["sips", "-Z", str(width), str(to)], check=True, capture_output=True)
            width = int(width * 0.8)
        out.append(to)
    return out


if __name__ == "__main__":
    for p in publish(sys.argv[1], sys.argv[2:]):
        print(p.relative_to(ROOT), p.stat().st_size)
