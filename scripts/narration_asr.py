"""ASR gate for the narrator clips: narration_asr.py <narration.json> <clip dir> <whisper model> <min>.
Transcribes each final <id>.wav with the local whisper (mlx_whisper, offline) and scores it against the line text (letters and digits only).
Prints one row per line and exits 1 if any line scores under min. Run by scripts/demo_narration.sh with the whisper venv's python."""
import difflib
import json
import re
import sys
from pathlib import Path


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


# whisper writes numbers as digits ("Agent 1", "$10,000") where the line spells them out: a second score leaves numbers out on both sides
NUMBERS = re.compile(r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
                     r"|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|dollars?)\b|[0-9$]")


def score(text: str, heard: str) -> float:
    def ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
    return max(ratio(text, heard), ratio(NUMBERS.sub("", text.lower()), NUMBERS.sub("", heard.lower())))


if __name__ == "__main__":
    import mlx_whisper

    src, clips, model, low = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], float(sys.argv[4])
    bad = []
    for line in json.loads(src.read_text()):
        heard = mlx_whisper.transcribe(str(clips / f"{line['id']}.wav"), path_or_hf_repo=model, language="en")["text"].strip()
        s = score(line["text"], heard)
        print(f"{line['id']:16} {s:.3f} {heard!r}", flush=True)
        if s < low:
            bad.append(line["id"])
    if bad:
        print(f"under {low}: {', '.join(bad)}", file=sys.stderr)
        sys.exit(1)
