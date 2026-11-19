"""stack.sh up rebuilds a synapse-app image whose source id label is not the id of what the Containerfile copies."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ID = ROOT / "scripts" / "app_src_id.sh"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


def src_id(repo) -> str:
    r = subprocess.run(["sh", str(SRC_ID), str(repo)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def make_repo(tmp_path):
    for p, text in {"synapse/a.py": "1", "prompts/p.md": "1", "deploy/requirements.lock": "1", "deploy/requirements-langgraph.lock": "1", "deploy/providers.toml": "1", "deploy/synapse.Dockerfile": "1", "tests/t.py": "1"}.items():
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_text(text)
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "x")
    return tmp_path


def test_id_follows_every_file_the_image_copies(tmp_path):
    repo = make_repo(tmp_path)
    base = src_id(repo)
    assert base == src_id(repo) and len(base) == 64
    (repo / "tests/t.py").write_text("2")  # not copied into the image
    assert src_id(repo) == base
    for rel in ("synapse/a.py", "prompts/p.md", "deploy/requirements.lock", "deploy/requirements-langgraph.lock", "deploy/providers.toml", "deploy/synapse.Dockerfile"):
        (repo / rel).write_text("2")  # an uncommitted edit counts: the image copies the working tree
        changed = src_id(repo)
        assert changed != base, rel
        (repo / rel).write_text("1")
        assert src_id(repo) == base
    (repo / "synapse/new.py").write_text("x")  # an untracked new file
    assert src_id(repo) != base
    (repo / "synapse/new.py").unlink()
    (repo / "synapse/a.py").unlink()  # a deleted tracked file
    assert src_id(repo) != base


def stale_fn(have: str, want: str) -> subprocess.CompletedProcess:
    text = (ROOT / "scripts" / "stack.sh").read_text()
    body = text[text.index("app_image_stale() {"):].split("\n}\n", 1)[0] + "\n}\n"
    return subprocess.run(["sh", "-c", f'{body}app_image_stale "$1" "$2"', "sh", have, want], capture_output=True, text=True, timeout=10)


def test_stale_when_the_label_is_missing_or_differs():
    assert stale_fn("", "abc").returncode == 0
    assert stale_fn("old", "abc").returncode == 0
    assert stale_fn("abc", "abc").returncode == 1


def test_up_rebuilds_with_the_label_and_never_removes_an_image():
    up = (ROOT / "scripts" / "stack.sh").read_text()
    build = (ROOT / "scripts" / "build_images.sh").read_text()
    assert 'build_images.sh" app' in up and "synapse.src" in build
    assert "image rm" not in up + build and "image prune" not in up + build and "system prune" not in up + build  # the help text only warns about volume prune


def test_an_up_stack_on_a_stale_image_is_refused_before_call_state_is_recreated():
    up = (ROOT / "scripts" / "stack.sh").read_text()
    branch = up[up.index("if report >/dev/null; then"):up.index('echo "stack already up"')]
    assert "app_image_stale" in branch and "down" in branch  # tells the caller to run down, then up
    assert branch.index("app_image_stale") < branch.index("compose up -d --no-deps --wait callstate")


def test_the_image_copies_the_providers_file_the_worker_needs_to_start():
    text = (ROOT / "deploy" / "synapse.Dockerfile").read_text()
    assert "COPY deploy/providers.toml deploy/providers.toml" in text  # WORKDIR /app: synapse.providers.config reads /app/deploy/providers.toml


def test_a_missing_deploy_file_fails_loudly(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "deploy/requirements-langgraph.lock").unlink()
    r = subprocess.run(["sh", str(SRC_ID), str(repo)], capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "requirements-langgraph.lock is missing" in r.stderr


def test_revision_label_is_passed_with_label_not_a_cached_build_arg():
    build = (ROOT / "scripts" / "build_images.sh").read_text()
    assert "--label org.opencontainers.image.revision=" in build and "--build-arg REVISION" not in build
