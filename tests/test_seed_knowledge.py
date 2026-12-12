"""knowledge: the corpus folder, its source, and the `up` check that stops on an empty one."""
import os
import subprocess
from pathlib import Path


from seed_fixtures import ROOT, seed  # noqa: F401  the fixture


def test_knowledge_fills_the_corpus_from_the_sample_and_a_second_run_changes_nothing(seed):
    corpus = Path(seed.env["KNOWLEDGE_CORPUS_DIR"])
    assert seed("knowledge", "--dry-run") == 3 and not corpus.exists()
    assert seed("knowledge") == 0 and "recreate knowledge" in seed.text
    src = ROOT / "seed" / "sample-bank" / "knowledge" / "docs"
    assert {p.name for p in corpus.glob("*.md")} == {p.name for p in src.glob("*.md")}
    assert seed("knowledge") == 0 and "recreate" not in seed.text and "created" not in seed.text
    assert seed("knowledge", "--check") == 0


def test_a_changed_document_is_drift_and_is_put_back(seed):
    seed("knowledge")
    victim = Path(seed.env["KNOWLEDGE_CORPUS_DIR"]) / "personal-loan.md"
    victim.write_text("edited")
    assert seed("knowledge", "--check") == 3 and "personal-loan.md: update" in seed.text
    assert seed("knowledge") == 0 and victim.read_bytes() == (ROOT / "seed/sample-bank/knowledge/docs/personal-loan.md").read_bytes()


def test_an_extra_document_stays_unless_forced(seed):
    seed("knowledge")
    extra = Path(seed.env["KNOWLEDGE_CORPUS_DIR"]) / "mine.md"
    extra.write_text("x")
    assert seed("knowledge", "--check") == 0 and seed("knowledge", "--dry-run") == 0 and "mine.md: extra" in seed.text
    assert seed("knowledge") == 0 and extra.exists()
    assert seed("knowledge", "--force", "--dry-run") == 3 and seed("knowledge", "--force") == 0 and not extra.exists()


def test_another_source_replaces_the_sample(seed, tmp_path):
    src = tmp_path / "memo"
    src.mkdir()
    (src / "memo-one.md").write_text("one")
    seed.env["KNOWLEDGE_CORPUS_SOURCE"] = str(src)
    assert seed("knowledge") == 0
    assert [p.name for p in Path(seed.env["KNOWLEDGE_CORPUS_DIR"]).glob("*.md")] == ["memo-one.md"]


def test_an_empty_source_or_the_same_folder_is_refused(seed, tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    seed.env["KNOWLEDGE_CORPUS_SOURCE"] = str(tmp_path / "empty")
    assert seed("knowledge") == 2 and "no Markdown documents" in capsys.readouterr().err
    seed.env["KNOWLEDGE_CORPUS_SOURCE"] = seed.env["KNOWLEDGE_CORPUS_DIR"] = str(ROOT / "seed/sample-bank/knowledge/docs")
    assert seed("knowledge") == 2 and "same folder" in capsys.readouterr().err


def test_stack_up_asks_for_the_corpus_first(tmp_path):
    text = (ROOT / "scripts" / "stack.sh").read_text()
    fns = text[text.index("corpus_dir() {"):text.index("up() {")]
    run = lambda env: subprocess.run(["sh", "-c", f'OUT="{tmp_path}"\n{fns}\ncorpus_check'], capture_output=True, text=True, env={**os.environ, **env})
    r = run({})
    assert r.returncode == 1 and "run first: scripts/seed knowledge" in r.stderr
    (tmp_path / "knowledge" / "docs").mkdir(parents=True)
    (tmp_path / "knowledge" / "docs" / "a.md").write_text("x")
    assert run({}).returncode == 0
    assert run({"KNOWLEDGE_CORPUS_DIR": str(tmp_path / "elsewhere")}).returncode == 1

