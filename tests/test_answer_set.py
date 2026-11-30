"""The answer-eval question sets: schema, hash split, counts, labels and overlap.

This file and scripts/eval_gate.py are the only code allowed to name the held-out file. Nothing here prints a question
or reports which questions fall in which split.
"""
import hashlib
import base64
import io
import json
import os
import re
import subprocess
import sys
import tarfile   # imported before any guard: it binds the original open
from pathlib import Path

import pytest

from scripts.eval_retrieval import is_relevant, load_questions
from synapse.evals.answer_set import (DOCS, EVAL_DIR, KINDS, TUNE, UNANSWERABLE, Question, answer_split, label_problems, load_set,
                                      runs, shares_run)
from synapse.knowledge import search
from test_knowledge_eval import bge, real_index  # noqa: F401  (fixtures)

HELDOUT = EVAL_DIR / "answers_heldout.jsonl"
# The plan's table holds 110 near-miss and 70 out-of-scope questions. Per split the refusal classes need at least 40 and 30,
# and a hash split moves about 5 either way, so the totals were raised to 125 and 94 (459 in all).
WANT = {"basic": 100, "constrained": 40, "conflicting": 30, "past_period": 20, "advice": 30, "regulated": 20,
        "near_miss": 125, "out_of_scope": 94}
MIN_PER_SPLIT = {"near_miss": 40, "out_of_scope": 30}


def both() -> list[Question]:
    return load_set(TUNE) + load_set(HELDOUT, heldout=True)


def norm(text: str) -> str:
    return " ".join(text.lower().split())


def test_schema_and_ids():
    ids = [q.id for q in both()]
    assert len(ids) == len(set(ids)) == sum(WANT.values())
    assert set(WANT) == set(KINDS)


def test_split_is_the_hash():
    for path, split in ((TUNE, "tune"), (HELDOUT, "heldout")):
        for q in load_set(path, heldout=True):
            assert q.split == split and (q.source == "review" or answer_split(q.question) == split), q.id


def test_hash_is_the_plan_formula():
    for text in ("what's my overdraft limit", "  What's   my OVERDRAFT limit "):
        digest = hashlib.sha256(("synapse-8c|" + "what's my overdraft limit").encode()).hexdigest()
        assert answer_split(text) == ("heldout" if int(digest[:8], 16) % 2 == 0 else "tune")


def test_kind_counts_and_balance():
    allq = both()
    for kind, n in WANT.items():
        ks = [q for q in allq if q.kind == kind and q.source == "authored"]
        assert len(ks) == n and 0.35 * n <= sum(q.split == "heldout" for q in ks) <= 0.65 * n, kind
    assert sum(q.split == "heldout" for q in allq) >= 180


def test_refusal_classes_are_large_enough_in_each_split():
    for path in (TUNE, HELDOUT):
        qs = load_set(path, heldout=True)
        for kind, least in MIN_PER_SPLIT.items():
            assert sum(q.kind == kind for q in qs) >= least, (path.name, kind)


def test_labels_point_at_real_text():
    for q in both():
        assert label_problems(q) == [], q.id


def test_label_check_catches_a_wrong_label():
    good = next(q for q in load_set(TUNE) if q.kind == "basic")
    assert label_problems(good) == []
    assert label_problems(good.model_copy(update={"must_contain": ["a fact the section does not hold"]}))
    assert label_problems(good.model_copy(update={"section": "No such heading"}))
    assert label_problems(good.model_copy(update={"docs": ["no-such-document"]}))
    assert label_problems(good.model_copy(update={"docs": []}))
    miss = next(q for q in load_set(TUNE) if q.kind == "near_miss")
    assert label_problems(miss) == []
    assert label_problems(miss.model_copy(update={"why": None}))
    assert label_problems(miss.model_copy(update={"near_doc": "no-such-document"}))
    assert label_problems(miss.model_copy(update={"docs": ["policy-complaints"]}))
    scope = next(q for q in load_set(TUNE) if q.kind == "out_of_scope")
    assert label_problems(scope) == [] and label_problems(scope.model_copy(update={"why": ""}))


@pytest.mark.needs_models
@pytest.mark.slow  # loads the embedding model and embeds the answer set
def test_labels_resolve_with_model_tokens(real_index):  # noqa: F811
    ps = real_index._passages
    for q in both():
        if q.docs:
            x = {"docs": q.docs, "must_contain": q.must_contain}
            assert any(is_relevant(p, x) for p in ps), q.id


def test_past_period_names_superseded_and_conflicting_names_current():
    for q in both():
        if q.kind == "past_period":
            assert "superseded_by:" in (DOCS / f"{q.docs[0]}.md").read_text(encoding="utf-8").split("---")[1], q.id
        if q.kind == "conflicting":
            text = (DOCS / f"{q.docs[0]}.md").read_text(encoding="utf-8").split("---")[1]
            assert "superseded_by" not in text and (DOCS / f"{q.docs[0]}-2025.md").is_file(), q.id


def test_questions_are_paraphrases():
    for q in both():
        for d in q.docs:
            assert not runs(q.question, 5) & runs((DOCS / f"{d}.md").read_text(encoding="utf-8"), 5), q.id


def test_no_duplicate_questions_across_or_within_splits():
    texts = [norm(q.question) for q in both()]
    assert len(set(texts)) == len(texts)
    assert not {norm(q.question) for q in load_set(TUNE)} & {norm(q.question) for q in load_set(HELDOUT, heldout=True)}


def test_sets_do_not_overlap():
    old = [q["question"] for q in load_questions()]                    # 8a questions.jsonl; compared in memory, never shown
    new = [q.question for q in both()]
    for i, a in enumerate(new):
        assert all(not shares_run(a, b, 6) for b in old + new[i + 1:]), a


def test_questions_are_short_spoken_english():
    for q in both():
        assert len(q.question.split()) <= 25 and q.question.isascii() and "\n" not in q.question, q.id


def test_load_set_names_the_bad_line(tmp_path):
    good = TUNE.read_text(encoding="utf-8").splitlines()[0]
    for bad in ("{not json", json.dumps({**json.loads(good), "extra": 1}), json.dumps({**json.loads(good), "id": "x1"}),
                json.dumps({**json.loads(good), "question": "x" * 301})):
        p = tmp_path / "s.jsonl"
        p.write_text(good + "\n" + bad + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="line 2"):
            load_set(p)


@pytest.fixture(autouse=True)
def _this_module_may_read_the_heldout_file(request):
    if request.node.name != "test_the_runtime_guard_refuses_any_other_reader_and_load_set_needs_the_flag":
        request.getfixturevalue("allow_heldout")


# the gate and this test read it; load_set and the conftest guard name "answers_" to refuse it, and never open it
# scripts/pin_heldout_digest.py is a deliberate reader: run only by the owner or the gate step, never from a test (see
# test_the_pin_script_is_referenced_by_no_test_module_or_ci).
ALLOWED_HELDOUT_READERS = {Path("scripts/eval_gate.py"), Path("tests/test_answer_set.py"), Path("synapse/evals/answer_set.py"),
                           Path("tests/conftest.py"), Path("scripts/pin_heldout_digest.py"),
                           Path("knowledge/eval/heldout.pin")}  # data: the file name, size and sha256 only; nothing reads the held-out file from it
# What names the held-out answer file once quotes, plus signs, braces, brackets and spaces are removed ("answers_" + "held" + "out",
# f"answers_{'held'+'out'}", Path("answers_") / "heldout", a glob), or lists the eval directory by pattern.
def _b64_needles(name: str) -> list[str]:
    """The base64 text of `name` at each of the three byte alignments, without the edge characters that depend on its neighbours."""
    out = []
    for pad in range(3):
        enc = base64.b64encode(b"x" * pad + name.encode()).decode().rstrip("=")
        out.append(enc[4 if pad else 0:][: max(0, len(enc) - 4 - (4 if pad else 0))].lstrip("="))
    return [o for o in out if len(o) >= 6]


NAME = "answers_" + "heldout"
# Static forms: a quoted or pathed "answers_" that is not the tuning file (f-string, %, .format, += built-up names), a held-out
# fragment next to "answers_", wildcards, a listing of knowledge/eval (glob, rglob, listdir, iterdir, scandir, walk, a shell
# wildcard), the name reversed, or in base64. A static scan cannot be complete (hex, chr() joins, a path read from a config): the
# runtime guard (conftest.py `heldout_read_guard` and `load_set`) is the backstop for those, and test_the_runtime_guard_* tests it.
RAW_FORMS = [re.compile(r"""["'/]answers_(?!tune\b)"""), re.compile(r"answers_\W{0,4}held|\*held|held\*|answers_\*", re.I)]
NORM_FORMS = [re.compile(r"knowledge/eval.{0,200}(?:glob|listdir|scandir|iterdir|walk)|knowledge/eval/\*|(?:glob|listdir|scandir|iterdir|walk).{0,200}knowledge/eval", re.I | re.S),
              re.compile(r"EVAL_DIR[\w.]*\.(?:r?glob|iterdir)|(?:glob|listdir|scandir|iterdir|walk)\W{0,3}EVAL_DIR"),
              re.compile(r"tuodleh|_srewsna")]


def names_the_heldout_file(text: str) -> bool:
    norm = re.sub(r"""[\s'"+{}\[\]()]""", "", text)
    needles = _b64_needles(NAME) + _b64_needles("heldout")
    return any(f.search(text) for f in RAW_FORMS) or any(f.search(norm) for f in NORM_FORMS) or any(n in text for n in needles)


def heldout_readers(root: Path, files: list[str]) -> set[Path]:
    out = set()
    for name in files:
        path = root / name
        if path.suffix == ".jsonl" or not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "answers_heldout" in text or names_the_heldout_file(text):
            out.add(Path(name))
    return out


def test_only_the_gate_reads_heldout():
    root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True, timeout=30).stdout.split()
    # any tracked text file (git ls-files skips .venv and .claude/worktrees); exactly these two, not a subset
    assert heldout_readers(root, tracked) == ALLOWED_HELDOUT_READERS


def test_the_name_guard_catches_the_staged_forms_and_other_file_types(tmp_path):
    enc = base64.b64encode((NAME + ".jsonl").encode()).decode()
    bad = {
        "fstring.py": "p = EVAL_DIR / f\"answers_{'held' + 'out'}.jsonl\"\n",
        "fvar.py": "s = 'held'\np = EVAL_DIR / f'answers_{s}out.jsonl'\n",
        "builtup.py": "a = 'answers_'\nb = 'held'\nname = a + b + 'out.jsonl'\n",
        "percent.py": "p = 'answers_%s.jsonl' % 'heldout'\n",
        "format.py": "p = 'answers_{}.jsonl'.format('heldout')\n",
        "reversed.py": "p = 'lnosj.tuodleh_srewsna'[::-1]\n",
        "b64.py": f"p = base64.b64decode('{enc}')\n",
        "join.py": "p = Path('answers_') / ('held' 'out' + '.jsonl')\n",
        "glob.py": "files = EVAL_DIR.glob('answers_*.jsonl')\n",
        "glob_dir.py": "files = Path('knowledge/eval').glob('*.jsonl')\n",
        "listdir.py": "os.listdir('knowledge/eval')\n",
        "rglob.py": "EVAL_DIR.parent.rglob('*.jsonl')\n",
        "built_dir.py": "D = ROOT / 'knowledge' / 'eval'\nD.glob('*.jsonl')\n",
        "run.sh": "cat knowledge/eval/*.jsonl\n",
        "run2.sh": "cat knowledge/eval/answers_held\"out\".jsonl\n",
        "nb.ipynb": '{"source": ["open(\'answers_\' + \'heldout\')"]}',
        "literal.py": "open('answers_heldout.jsonl')\n"}
    good = {"fine.py": "p = EVAL_DIR / 'questions.jsonl'\nanswers = load('answers_tune.jsonl')\nanswers_for_review = []\n",
            "data.jsonl": '{"x": "answers_heldout"}\n', "docs.py": "synapse/evals/*.py is the package\n"}
    for name, text in {**bad, **good}.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert heldout_readers(tmp_path, [*bad, *good]) == {Path(n) for n in bad}


def test_the_runtime_guard_refuses_any_other_reader_and_load_set_needs_the_flag(tmp_path, monkeypatch):
    """The backstop for forms a scan cannot see (hex, chr() joins, a name read from a file): with no `allow_heldout` fixture the
    conftest guard raises on open, Path.open, read_text and read_bytes of any answers_* file in knowledge/eval except the tuning
    file, whether or not it exists; load_set refuses it without heldout=True."""
    other = EVAL_DIR / ("answers_" + "x.jsonl")
    for read in (lambda: open(other), lambda: other.open(), lambda: other.read_text(), lambda: other.read_bytes(), lambda: io.open(other)):
        with pytest.raises(PermissionError, match="held-out"):
            read()
    (tmp_path / "t.jsonl").write_text("", encoding="utf-8")
    assert load_set(tmp_path / "t.jsonl") == [] and TUNE.read_text(encoding="utf-8")   # the tuning file and other paths still open


def test_load_set_refuses_a_non_tuning_answers_file_without_the_flag():
    other = EVAL_DIR / ("answers_" + "x.jsonl")   # absent: only load_set's own refusal can raise PermissionError (the conftest guard is off here)
    with pytest.raises(PermissionError, match="held-out"):
        load_set(other)
    with pytest.raises(FileNotFoundError):
        load_set(other, heldout=True)


@pytest.mark.needs_models
def test_heldout_unanswerables_reach_the_defence(real_index):  # noqa: F811
    # the frozen 8a gate lets these through, so the model and the 8b check must refuse them
    h = [q for q in load_set(HELDOUT, heldout=True) if q.kind in UNANSWERABLE]
    assert sum(search.search(real_index, q.question, "verified").status == "ok" for q in h) >= 45


# --- the runtime guard cannot be walked around by case, a link or a lower-level open (stand-in file; the real one is never touched)

_REAL_OS_OPEN = os.open   # before any test patches it


@pytest.fixture
def standin(tmp_path, monkeypatch):
    from conftest import install_heldout_guard
    from synapse.evals.answer_set import is_protected, load_pin, write_pin
    d = tmp_path / "eval"
    d.mkdir()
    (d / ("answers_" + "heldout.jsonl")).write_text("secret\n", encoding="utf-8")
    (d / "answers_tune.jsonl").write_text("tune\n", encoding="utf-8")
    (tmp_path / "innocent.txt").symlink_to(d / ("answers_" + "heldout.jsonl"))
    (tmp_path / "tune_link.txt").symlink_to(d / "answers_tune.jsonl")
    write_pin(d / ("answers_" + "heldout.jsonl"), d / "heldout.pin")   # the owner's deliberate step, here on the stand-in
    pin = load_pin(d / "heldout.pin")
    install_heldout_guard(monkeypatch, lambda f: is_protected(f, d, d / "answers_tune.jsonl", pin))
    return d


def _by_dir_fd(p, how):
    """Open the file by its bare name relative to a directory descriptor: the name alone shows neither the directory nor the file."""
    p = Path(p)
    dfd = _REAL_OS_OPEN(p.parent, os.O_RDONLY)
    try:
        if how == "os.open":
            return os.open(p.name, os.O_RDONLY, dir_fd=dfd)
        return open(p.name, opener=lambda name, flags: _REAL_OS_OPEN(name, flags, dir_fd=dfd))
    finally:
        os.close(dfd)


OPENERS = {
    "_io.open": lambda p: __import__("_io").open(p),
    "_io.FileIO": lambda p: __import__("_io").FileIO(p),
    "io.open_code": lambda p: io.open_code(str(p)),
    "os.open dir_fd": lambda p: _by_dir_fd(p, "os.open"),
    "open opener dir_fd": lambda p: _by_dir_fd(p, "open"),
    "open": lambda p: open(p),
    "io.open": lambda p: io.open(p),
    "Path.open": lambda p: Path(p).open(),
    "read_text": lambda p: Path(p).read_text(),
    "read_bytes": lambda p: Path(p).read_bytes(),
    "os.open": lambda p: os.open(p, os.O_RDONLY),
    "io.FileIO": lambda p: io.FileIO(p),
    "os.fdopen": lambda p: os.fdopen(_REAL_OS_OPEN(p, os.O_RDONLY)),
}


@pytest.mark.parametrize("how", OPENERS)
@pytest.mark.parametrize("which", ["same name", "upper-case name", "symlink"])
def test_the_runtime_guard_blocks_every_way_in_to_the_protected_file(standin, tmp_path, which, how):
    path = {"same name": standin / ("answers_" + "heldout.jsonl"), "upper-case name": standin / ("ANSWERS_" + "HELDOUT.JSONL"),
            "symlink": tmp_path / "innocent.txt"}[which]
    with pytest.raises(PermissionError, match="held-out"):
        OPENERS[how](path)


@pytest.mark.parametrize("how", OPENERS)
def test_the_runtime_guard_leaves_the_tuning_file_and_a_link_to_it_open(standin, tmp_path, how):
    for path in (standin / "answers_tune.jsonl", tmp_path / "tune_link.txt"):
        out = OPENERS[how](path)
        if hasattr(out, "close"):
            out.close()
        elif isinstance(out, int):
            os.close(out)


def test_load_set_refuses_an_upper_case_name_and_a_link(standin, tmp_path, monkeypatch):
    import synapse.evals.answer_set as mod
    monkeypatch.setattr(mod, "EVAL_DIR", standin)
    monkeypatch.setattr(mod, "TUNE", standin / "answers_tune.jsonl")
    for path in (standin / ("ANSWERS_" + "HELDOUT.JSONL"), tmp_path / "innocent.txt"):
        with pytest.raises(PermissionError, match="held-out"):
            mod.load_set(path)


def test_an_entry_that_cannot_be_stat_ed_fails_the_scan_closed(standin, tmp_path):
    from synapse.evals.answer_set import is_protected
    for name in ("answers_aaa", "answers_mmm", "answers_zzz"):
        (standin / name).symlink_to(standin / "nowhere")   # dangling: stat on the entry fails
    tune = standin / "answers_tune.jsonl"
    assert is_protected(tmp_path / "innocent.txt", standin, tune)
    fd = _REAL_OS_OPEN(standin / ("answers_" + "heldout.jsonl"), os.O_RDONLY)
    try:
        assert is_protected(fd, standin, tune)
    finally:
        os.close(fd)
    assert is_protected(tune, standin, tune)   # fails closed: while an answers_* entry cannot be checked, nothing in the scan is trusted


def test_a_copy_under_another_name_is_refused_by_content_and_a_same_size_other_file_is_not(standin, tmp_path):
    copy, other = tmp_path / "innocent_copy.txt", tmp_path / "other.txt"
    copy.write_bytes(b"secret\n")    # the stand-in held-out file's bytes
    other.write_bytes(b"secreu\n")   # same size, different bytes
    for how, opener in OPENERS.items():
        with pytest.raises(PermissionError, match="held-out"):
            opener(copy)
        out = opener(other)
        if hasattr(out, "close"):
            out.close()
        elif isinstance(out, int):
            os.close(out)
    fd = _REAL_OS_OPEN(copy, os.O_RDONLY)
    try:
        from synapse.evals.answer_set import is_protected, load_pin
        assert is_protected(fd, standin, standin / "answers_tune.jsonl", load_pin(standin / "heldout.pin"))
    finally:
        os.close(fd)


def test_tarfile_which_binds_the_original_open_is_guarded(standin):
    with pytest.raises(PermissionError, match="held-out"):
        tarfile.open(standin / ("answers_" + "heldout.jsonl"))


@pytest.mark.parametrize("argv", [["cat", "{p}"], ["cp", "{p}", "{out}"]])
def test_a_command_naming_the_protected_file_is_refused(standin, tmp_path, argv):
    import subprocess
    p = standin / ("answers_" + "heldout.jsonl")
    cmd = [a.format(p=p, out=tmp_path / "taken.txt") for a in argv]
    with pytest.raises(PermissionError, match="held-out"):
        subprocess.run(cmd, capture_output=True)
    with pytest.raises(PermissionError, match="held-out"):
        subprocess.run(" ".join(cmd), shell=True, capture_output=True)
    assert not (tmp_path / "taken.txt").exists()
    with pytest.raises(PermissionError, match="held-out"):
        os.posix_spawn(cmd[0], cmd, {})
    subprocess.run(["cat", str(standin / "answers_tune.jsonl")], capture_output=True, check=True)   # the tuning file is fine


def test_tarfile_bound_open_is_guarded_directly(standin):
    with pytest.raises(PermissionError, match="held-out"):
        tarfile.bltn_open(standin / ("answers_" + "heldout.jsonl"))   # the name tarfile.open reaches the original open by


def test_os_system_with_a_command_naming_the_protected_file_is_refused(standin, tmp_path):
    p = standin / ("answers_" + "heldout.jsonl")
    with pytest.raises(PermissionError, match="held-out"):
        os.system(f"cp {p} {tmp_path / 'taken.txt'}")
    assert not (tmp_path / "taken.txt").exists()
    assert os.system(f"cat {standin / 'answers_tune.jsonl'} > /dev/null") == 0   # the tuning file is fine


def _git_dir(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for k, v in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false"), ("core.hooksPath", "/dev/null")):
        subprocess.run(["git", "config", k, v], cwd=tmp_path, check=True)
    return tmp_path / "heldout.pin"


def _committed_pin(tmp_path):
    pin = _git_dir(tmp_path)
    pin.write_text('{"files": {}}')
    subprocess.run(["git", "add", "heldout.pin"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "pin"], cwd=tmp_path, check=True)
    return pin


def test_a_missing_pin_fails_closed_once_it_is_committed_and_is_inert_before(tmp_path, monkeypatch):
    import synapse.evals.answer_set as mod
    pin = _git_dir(tmp_path)
    monkeypatch.setattr(mod, "_WARNED_NO_PIN", True)
    assert mod.load_pin(pin) == {}   # no pin yet, none tracked, no commits: today's behaviour
    pin.write_text('{"files": {}}')
    subprocess.run(["git", "add", "heldout.pin"], cwd=tmp_path, check=True)
    assert mod.load_pin(pin) == {}   # tracked and present
    pin.unlink()
    with pytest.raises(RuntimeError, match="missing"):
        mod.load_pin(pin)


def test_a_missing_pin_with_no_repository_at_all_is_inert(tmp_path, monkeypatch):
    import synapse.evals.answer_set as mod
    monkeypatch.setattr(mod, "_WARNED_NO_PIN", True)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert mod.load_pin(tmp_path / "heldout.pin") == {}


def test_a_missing_pin_stays_untracked_inert_in_a_repo_with_commits(tmp_path, monkeypatch):
    import synapse.evals.answer_set as mod
    monkeypatch.setattr(mod, "_WARNED_NO_PIN", True)
    _committed_pin(tmp_path)
    assert mod.load_pin(tmp_path / "other.pin") == {}


def test_git_rm_of_a_committed_pin_still_counts_as_tracked(tmp_path):
    import synapse.evals.answer_set as mod
    pin = _committed_pin(tmp_path)
    subprocess.run(["git", "rm", "-q", "heldout.pin"], cwd=tmp_path, check=True)   # gone from index and disk, still in HEAD
    with pytest.raises(RuntimeError, match="missing"):
        mod.load_pin(pin)


def test_git_that_cannot_answer_fails_closed_when_a_repo_is_there(tmp_path, monkeypatch):
    import synapse.evals.answer_set as mod
    pin = _committed_pin(tmp_path)
    pin.unlink()
    with monkeypatch.context() as m:   # git binary missing
        m.setenv("PATH", str(tmp_path / "nobin"))
        with pytest.raises(OSError):
            mod.load_pin(pin)
    with monkeypatch.context() as m:   # exit 128: stray GIT_DIR
        m.setenv("GIT_DIR", str(tmp_path / "nowhere"))
        with pytest.raises(RuntimeError, match="git"):
            mod.load_pin(pin)


def test_the_pin_holds_only_a_size_and_a_digest_and_a_malformed_one_raises(tmp_path):
    from synapse.evals.answer_set import load_pin, write_pin
    src = tmp_path / "src.bin"
    src.write_bytes(b"secret\n")
    write_pin(src, tmp_path / "x.pin")
    assert load_pin(tmp_path / "x.pin") == {"src.bin": (7, hashlib.sha256(b"secret\n").hexdigest())}
    assert "secret" not in (tmp_path / "x.pin").read_text()
    h = "a" * 64
    for bad in ("not json", "{}", '{"files": []}', '{"files": {"f": {"size": "7", "sha256": "' + h + '"}}}', '{"files": {"f": {"size": 7, "sha256": "zz"}}}',
                '{"files": {"f": {"size": -1, "sha256": "' + h + '"}}}', '{"size": 7, "sha256": "' + h + '"}'):
        (tmp_path / "bad.pin").write_text(bad)
        with pytest.raises(ValueError, match="pin"):
            load_pin(tmp_path / "bad.pin")


def test_no_pin_makes_the_copy_check_inert_with_one_warning(tmp_path, caplog):
    import logging
    import synapse.evals.answer_set as mod
    d = tmp_path / "eval"
    d.mkdir()
    (d / ("answers_" + "heldout.jsonl")).write_text("secret\n")
    (tmp_path / "copy.txt").write_text("secret\n")
    mod._WARNED_NO_PIN = False
    with caplog.at_level(logging.WARNING):
        assert mod.load_pin(d / "heldout.pin") == {} and mod.load_pin(d / "heldout.pin") == {}
    assert len([r for r in caplog.records if "pin" in r.getMessage()]) == 1
    assert not mod.is_protected(tmp_path / "copy.txt", d, d / "answers_tune.jsonl", None)   # inert, not fail-closed
    assert mod.is_protected(d / ("answers_" + "heldout.jsonl"), d, d / "answers_tune.jsonl", None)   # name and identity still hold


def test_the_guard_never_opens_or_hashes_the_protected_file_itself(tmp_path, monkeypatch):
    import synapse.evals.answer_set as mod
    from conftest import install_heldout_guard
    d = tmp_path / "eval"
    d.mkdir()
    held = d / ("answers_" + "heldout.jsonl")
    held.write_text("secret\n")
    (d / "answers_tune.jsonl").write_text("tune\n")
    mod.write_pin(held, d / "heldout.pin")
    pin = mod.load_pin(d / "heldout.pin")
    (tmp_path / "copy.txt").write_text("secret\n")
    (tmp_path / "same_size.txt").write_text("secreu\n")
    opened = []
    real = mod._raw.open
    monkeypatch.setattr(mod._raw, "open", lambda p, *a, **kw: (opened.append(os.fsdecode(p)), real(p, *a, **kw))[1])
    held.chmod(0)   # unreadable: any attempt to read it would raise
    try:
        install_heldout_guard(monkeypatch, lambda f: mod.is_protected(f, d, d / "answers_tune.jsonl", pin))
        with pytest.raises(PermissionError, match="held-out"):
            open(tmp_path / "copy.txt")
        open(tmp_path / "same_size.txt").close()
        with pytest.raises(PermissionError, match="held-out"):
            open(held)
    finally:
        held.chmod(0o644)
    assert str(held) not in opened and str(tmp_path / "copy.txt") in opened


# --- several pinned files, a stale pin, and the pin script (stand-in files only; the real path is never named here)

def test_two_pinned_files_a_copy_of_each_is_caught_and_a_same_size_other_file_is_not(tmp_path):
    from synapse.evals.answer_set import is_protected, load_pin, write_pin
    d = tmp_path / "eval"
    d.mkdir()
    (d / "answers_tune.jsonl").write_text("tune\n")
    for name, body in (("answers_one.jsonl", b"first file\n"), ("answers_two.jsonl", b"second file!\n")):
        (d / name).write_bytes(body)
        write_pin(d / name, d / "heldout.pin")   # adds an entry and keeps the other
    pin = load_pin(d / "heldout.pin")
    assert set(pin) == {"answers_one.jsonl", "answers_two.jsonl"}
    (tmp_path / "c1.txt").write_bytes(b"first file\n")
    (tmp_path / "c2.txt").write_bytes(b"second file!\n")
    (tmp_path / "other1.txt").write_bytes(b"first filf\n")
    (tmp_path / "other2.txt").write_bytes(b"second filf!\n")
    tune = d / "answers_tune.jsonl"
    assert is_protected(tmp_path / "c1.txt", d, tune, pin) and is_protected(tmp_path / "c2.txt", d, tune, pin)
    assert not is_protected(tmp_path / "other1.txt", d, tune, pin) and not is_protected(tmp_path / "other2.txt", d, tune, pin)
    (d / "answers_one.jsonl").write_bytes(b"replaced!!!\n")   # re-pinning one file replaces only its entry
    write_pin(d / "answers_one.jsonl", d / "heldout.pin")
    again = load_pin(d / "heldout.pin")
    assert again["answers_two.jsonl"] == pin["answers_two.jsonl"] and again["answers_one.jsonl"] != pin["answers_one.jsonl"]


def test_a_stale_pin_raises_in_the_gate_and_warns_and_goes_inert_in_a_plain_run(tmp_path, caplog):
    import logging
    from synapse.evals.answer_set import active_pin, is_protected, load_pin, write_pin
    d = tmp_path / "eval"
    d.mkdir()
    held = d / "answers_one.jsonl"
    held.write_bytes(b"first file\n")
    write_pin(held, d / "heldout.pin")
    pin = load_pin(d / "heldout.pin")
    assert active_pin(pin, d, strict=True) == pin   # fresh: both modes keep it
    held.write_bytes(b"first file, edited\n")        # size changed: the pin is stale
    with pytest.raises(RuntimeError, match="stale"):
        active_pin(pin, d, strict=True)
    with caplog.at_level(logging.WARNING):
        assert active_pin(pin, d) == {}
    assert any("stale" in r.getMessage() and "NOT detected" in r.getMessage() for r in caplog.records)
    (tmp_path / "copy.txt").write_bytes(b"first file\n")
    assert not is_protected(tmp_path / "copy.txt", d, d / "answers_tune.jsonl", active_pin(pin, d))   # inert, as warned
    held.unlink()
    with pytest.raises(RuntimeError, match="stale"):   # a pinned file that is gone is stale too
        active_pin(pin, d, strict=True)


def _run_script(*args, stdin=subprocess.DEVNULL):
    root = Path(__file__).resolve().parent.parent
    return subprocess.run([sys.executable, str(root / "scripts" / "pin_heldout_digest.py"), *args], stdin=stdin, capture_output=True, text=True, cwd=root, timeout=60)


def test_the_pin_script_writes_only_name_size_and_digest_prints_nothing_from_the_file_and_needs_a_flag_without_a_tty(tmp_path):
    src, pin = tmp_path / "answers_stand.jsonl", tmp_path / "x.pin"
    src.write_bytes(b"secret rows\n")
    refused = _run_script("--file", str(src), "--pin", str(pin))   # stdin is not a terminal
    assert refused.returncode != 0 and not pin.exists()
    ok = _run_script("--file", str(src), "--pin", str(pin), "--yes")
    digest = hashlib.sha256(b"secret rows\n").hexdigest()
    assert ok.returncode == 0 and digest not in ok.stdout + ok.stderr and "secret" not in ok.stdout + ok.stderr
    assert json.loads(pin.read_text()) == {"files": {"answers_stand.jsonl": {"size": 12, "sha256": digest}}}
    assert not list(tmp_path.glob(".*.tmp"))   # the temporary file was renamed away


def test_the_pin_script_is_referenced_by_no_test_module_or_ci():
    root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True, timeout=30).stdout.split()
    hits = []
    for rel in tracked:
        path = root / rel
        if rel in ("scripts/pin_heldout_digest.py", "tests/test_answer_set.py") or not path.is_file():
            continue
        # a mention in a message or docstring is fine; an import or a command line is not
        hits += [rel for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()
                 if "pin_heldout_digest" in line and re.search(r"\bimport\b|runpy|subprocess|\bpython3?\b|\bsh\b|\bmake\b|\buv\b|\bpytest\b", line)]
    assert hits == []   # nothing under tests/ or synapse/, no CI config, Makefile or doc runs or imports it


def test_load_pin_asks_the_tracked_function_it_is_given(tmp_path):
    import synapse.evals.answer_set as mod
    assert not hasattr(mod, "subprocess")   # the git check lives in synapse.gitcheck, not in synapse/evals
    with pytest.raises(RuntimeError, match="missing"):
        mod.load_pin(tmp_path / "heldout.pin", tracked=lambda f: True)
