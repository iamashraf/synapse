"""Check deploy/manifest.toml: recorded SHA-256 of fetched files, and that every entry is approved."""
import hashlib
import os
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAFE_SUFFIXES = {".safetensors", ".onnx"}
KINDS = ("file", "image", "packages", "build", "tool")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _path(entry: dict) -> Path:
    p = Path(entry["path"]).expanduser()
    return p if p.is_absolute() else ROOT / p


def check(entry: dict) -> str | None:
    path = _path(entry)
    if not path.is_file():
        return f"missing: {entry['name']} ({path})"
    if path.suffix not in SAFE_SUFFIXES and not str(entry.get("format_checked", "")).strip():
        return f"format: {entry['name']} is {path.suffix or 'unknown'}; only .safetensors or .onnx without a format_checked reason"
    if not entry.get("sha256"):
        return f"sha256 missing: {entry['name']}"
    if sha256_of(path) != entry["sha256"]:
        return f"sha256 mismatch: {entry['name']}"
    return None


def load() -> dict:
    with open(os.environ.get("MANIFEST", ROOT / "deploy" / "manifest.toml"), "rb") as f:
        return tomllib.load(f)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"files", "approved", "refs", "placeholders"}:
        print("usage: verify_manifest.py files [--strict] | approved | refs COMPOSE_FILE | placeholders")
        return 2
    manifest = load()
    if argv[0] == "refs":
        # the digest-pinned images of a compose file, which setup.sh pulls and stack.sh up needs
        if len(argv) != 2:
            print("usage: verify_manifest.py refs COMPOSE_FILE")
            return 2
        text = Path(argv[1]).read_text()
        # telemetry is opt-in: a service carrying only the `otel` profile needs its image only under STACK_OTEL=1
        images = []
        for block in re.split(r"^  (?=\S[^\n]*:\s*$)", text, flags=re.M)[1:]:
            ref = re.search(r"^    image: (\S+@sha256:[0-9a-f]+)$", block, re.M)
            if ref and not (os.environ.get("STACK_OTEL") != "1" and re.search(r"^    profiles: \[otel\]", block, re.M)):
                images.append(ref.group(1))
        print("\n".join(images))
        return 0
    if unknown := [k for k in manifest if k not in KINDS]:
        print("\n".join(f"unknown table: {k}" for k in unknown))
        return 1
    if argv[0] == "placeholders":
        # `files --strict` skips an optional entry that is not on disk, so an unfilled MLX entry (zero hash, or a snapshot folder not yet
        # known) passes it. stack.sh refuses STACK_TTS_MLX=1 while any entry is still unfilled.
        bad = [e["name"] for e in manifest.get("file", [])
               if set(e.get("sha256", "")) <= {"0"} or "REVISION_PLACEHOLDER" in f"{e.get('path', '')}{e.get('url', '')}"]
        if bad:
            print("\n".join(f"placeholder: {n}" for n in bad))
        return 1 if bad else 0
    if argv[0] == "approved":
        bad = [f"not approved: {e['name']}" for kind in KINDS for e in manifest.get(kind, []) if e.get("approved") is not True]
        if bad:
            print("\n".join(bad))
        return 1 if bad else 0
    strict = "--strict" in argv[1:]
    failures = 0
    for e in manifest.get("file", []):
        if e.get("optional") and not _path(e).exists():
            continue  # not fetched on this machine; a file that is on disk still gets the full check
        if e.get("url") and not _path(e).exists():
            print(f"not fetched: {e['name']}")
            failures += strict
        elif err := check(e):
            print(err)
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
