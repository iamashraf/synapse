"""synapse-app always bakes a fresh console and customer bundle: the Dockerfile builds them in a digest-pinned node stage (npm ci, lockfile),
and .containerignore keeps the git-ignored prebuilt dist/node_modules out of the context, so a stale dist cannot be copied in."""
import re
from pathlib import Path

import pytest
from scan_roots import SYNAPSE, scan

ROOT = Path(__file__).resolve().parents[1]
WEB = "synapse/console/web"
NODE = re.compile(r"^FROM (docker\.io/library/node:\S+@sha256:[0-9a-f]{64}) AS web$", re.M)


def problems(df: str, ign: str, manifest: str) -> list[str]:
    out = []
    if not all(re.search(r"@sha256:[0-9a-f]{64}", f) for f in re.findall(r"^FROM (\S+)", df, re.M)):
        out.append("a FROM is not digest-pinned")
    m = NODE.search(df)
    if not m:
        out.append("no digest-pinned node stage named web")
    elif m.group(1) not in manifest:
        out.append("node image is not in deploy/manifest.toml")
    if not re.search(r"^RUN .*npm ci\b.*$", df, re.M):
        out.append("no npm ci (lockfile install)")
    for cmd in ("npm run build", "npm run build:customer"):
        if not re.search(rf"{re.escape(cmd)}(\s|$)", df):
            out.append(f"no {cmd}")
    for d in ("dist", "dist-customer"):
        if not re.search(rf"^COPY --from=web /web/{d} {WEB}/{d}$", df, re.M):
            out.append(f"{d} is not copied from the web stage to {WEB}/{d}")
    lines = ign.splitlines()
    if lines[:1] != ["*"]:
        out.append(".containerignore is not deny-all")
    for p in ("node_modules", "dist", "dist-customer"):
        if f"{WEB}/{p}" not in lines or lines.index(f"{WEB}/{p}") < lines.index("!synapse"):
            out.append(f"{p} is not ignored after !synapse")
    return out


def files():
    return [(ROOT / p).read_text() for p in ("deploy/synapse.Dockerfile", ".containerignore", "deploy/manifest.toml")]


def test_dockerfile_builds_a_fresh_web_bundle():
    assert problems(*files()) == []


def test_each_mutant_is_caught():
    df, ign, man = files()
    mutants = {
        "stage removed": (re.sub(r"(?s)^FROM docker.io/library/node.*?\n(?=FROM )", "", df, flags=re.M), ign, man),
        "stage unpinned": (re.sub(r"(library/node:\S+)@sha256:[0-9a-f]{64}", r"\1", df), ign, man),
        "npm ci -> npm install": (df.replace("npm ci", "npm install"), ign, man),
        "customer build removed": (df.replace(" && npm run build:customer", ""), ign, man),
        "wrong dist path": (df.replace("COPY --from=web /web/dist ", "COPY --from=web /web/build "), ign, man),
        "customer dist not copied": (df.replace(f"COPY --from=web /web/dist-customer {WEB}/dist-customer", ""), ign, man),
        "stale dist let into context": (df, ign.replace(f"{WEB}/dist\n", ""), man),
        "node_modules let into context": (df, ign.replace(f"{WEB}/node_modules\n", ""), man),
        "ignore no longer deny-all": (df, ign.replace("*\n", "", 1), man),
        "node image missing from manifest": (df, ign, man.replace("library/node", "library/nodex")),
    }
    for name, args in mutants.items():
        assert problems(*args), name


def test_every_copy_source_is_let_into_the_context():
    """.containerignore is deny-all, so a COPY source with no `!top-level` rule fails the build (seed/ did on the aad deploy)."""
    allowed = {l[1:].split("/")[0] for l in (ROOT / ".containerignore").read_text().splitlines() if l.startswith("!")}
    df = (ROOT / "deploy/synapse.Dockerfile").read_text()
    sources = [s for l in df.splitlines() if l.startswith("COPY ") and "--from=" not in l
               for s in l.split()[1:-1] if not s.startswith("--")]
    missing = [s for s in sources if s.split("/")[0] not in allowed]
    assert sources and not missing, f"not let in by .containerignore: {missing}"


def test_demo_build_passes_the_demo_phone_arg():
    sh = (ROOT / "scripts/build_images.sh").read_text()
    assert '"${STACK_DEMO:-0}" = 1' in sh and "--build-arg VITE_DEMO_PHONE=1" in sh
    assert re.search(r"^ARG VITE_DEMO_PHONE$", (ROOT / "deploy/synapse.Dockerfile").read_text(), re.M)


@pytest.mark.parametrize("path", ["deploy/tts/Dockerfile", "deploy/livekit.Dockerfile"])
def test_every_named_build_stage_carries_a_static_stage_label(path):
    """Left-over intermediate stages can be found later with `--filter label=com.synapse.stage`. A static value: an ARG one goes stale in the cache."""
    stages = re.split(r"(?m)^FROM ", (ROOT / path).read_text())[1:]
    named = [(m.group(1), s) for s in stages if (m := re.match(r"\S+ AS (\S+)\n", s))]
    assert named
    for name, body in named:
        assert re.search(rf"(?m)^LABEL com\.synapse\.stage={re.escape(name)}$", body), f"{path}: stage {name} has no LABEL com.synapse.stage={name}"


SEED_NOT_IN_IMAGE = ["knowledge", "connectors.template.json", "escalation.json", "lines.json", "tools.json", "mcp-apps"]


def test_the_image_ships_only_the_seed_data_read_at_run_time():
    """D7: the sample corpus is outside the image (KNOWLEDGE_CORPUS_DIR, seeded by scripts/seed knowledge); the other seed files are
    read only by the host-side seeder (synapse/seeding), never by a service."""
    lines = (ROOT / ".containerignore").read_text().splitlines()
    for name in SEED_NOT_IN_IMAGE + ["../slates"]:
        rule = f"seed/sample-bank/{name}" if name != "../slates" else "seed/slates"
        assert rule in lines and lines.index(rule) > lines.index("!seed"), rule
    for path in scan(SYNAPSE, "*.py", 400):
        if "seeding" in path.parts or "web" in path.parts:
            continue
        text = path.read_text()
        for name in SEED_NOT_IN_IMAGE[1:]:
            assert f'"{name}"' not in text, f"{path} reads seed/sample-bank/{name}, which the image no longer holds"
