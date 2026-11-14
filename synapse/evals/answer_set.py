"""Question sets for evaluating spoken ANSWERS from the knowledge service (piece 8c).

One file per split, in knowledge/eval/: `answers_tune.jsonl` and the held-out file. The split is a hash of the question
text, so no author chooses it. This module names only the tuning file: the held-out path is not a constant, so
importing this module cannot read it. Only the gate script and this module's test name the held-out file.

Authoring rule:
1. Write every question from the documents only. Never run the answer system, the gate or a model while writing.
2. Phrase questions the way a caller speaks. No 5-word run may be copied from an expected document.
3. For near_miss, confirm by reading the corpus text that no document answers it. `near_doc` names the closest document
   and `why` says what is missing. Every out_of_scope question records `why` it is not about this bank's documents.
4. No question may repeat, or share a 6-word run with, any 8a question or any other new question.
5. Write all questions, then compute each one's split with `answer_split`. Write it to the file that split names. Never
   move a question by choice.
6. After the task's commit, question text is frozen. Only a label (docs, section, must_contain, near_doc, why) that a
   test proves wrong may change.
7. Questions from human review always go to the tuning set, marked source "review". They are dropped if they repeat or
   share a 6-word run with any held-out question.

Answerable questions record the document (`docs`), the heading of the section that answers them (`section`) and the
facts a correct answer must contain (`must_contain`, each a substring of that section).
"""
import hashlib
import json
import logging
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent.parent.parent
EVAL_DIR = ROOT / "knowledge" / "eval"
DOCS = ROOT / "knowledge" / "docs"
TUNE = EVAL_DIR / "answers_tune.jsonl"
KINDS = ("basic", "constrained", "conflicting", "past_period", "advice", "regulated", "near_miss", "out_of_scope")
UNANSWERABLE = {"near_miss", "out_of_scope"}


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^a\d{3}$")
    split: Literal["tune", "heldout"]
    kind: Literal["basic", "constrained", "conflicting", "past_period", "advice", "regulated", "near_miss", "out_of_scope"]
    question: str = Field(min_length=1, max_length=300)
    docs: list[str]
    must_contain: list[str]
    near_doc: str | None = None
    section: str | None = None   # heading of the section that answers the question (answerable kinds)
    why: str | None = None       # why no document answers it (near_miss, out_of_scope)
    source: Literal["authored", "review"] = "authored"


def answer_split(question: str) -> Literal["tune", "heldout"]:
    digest = hashlib.sha256(("synapse-8c|" + " ".join(question.lower().split())).encode()).hexdigest()
    return "heldout" if int(digest[:8], 16) % 2 == 0 else "tune"


def _identity(st: os.stat_result) -> tuple[int, int]:
    return st.st_dev, st.st_ino


try:
    import posix as _raw   # the C open, which no test patch of os.open can replace
except ImportError:   # pragma: no cover
    _raw = os
PIN = EVAL_DIR / "heldout.pin"   # not an answers_* name; written by scripts/pin_heldout_digest.py
_WARNED_NO_PIN = False
log = logging.getLogger(__name__)
Pin = dict[str, tuple[int, str]]   # held-out file name -> (size in bytes, sha256 hex)


def _digest_fd(fd: int, size: int) -> str:
    """sha256 (hex) of the first `size` bytes behind a descriptor. Reads with pread (no seek)."""
    h, off = hashlib.sha256(), 0
    while off < size and (chunk := os.pread(fd, min(1 << 20, size - off), off)):
        h.update(chunk)
        off += len(chunk)
    return h.hexdigest()


def _sha256(source, size: int) -> str:
    if isinstance(source, int):
        return _digest_fd(source, size)
    fd = _raw.open(source, os.O_RDONLY)
    try:
        return _digest_fd(fd, size)
    finally:
        os.close(fd)


def _parse_pin(text: str, where) -> Pin:
    try:
        files = json.loads(text)["files"]
        out = {}
        for name, e in files.items():
            size, digest = e["size"], e["sha256"]
            if not isinstance(name, str) or not name or type(size) is not int or size < 0 or not isinstance(digest, str) \
                    or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError
            out[name] = (size, digest)
        return out
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f"malformed held-out pin {where}: expected " + '{"files": {"<file name>": {"size": int, "sha256": "<64 hex>"}}}') from None


def write_pin(file: Path, pin: Path = PIN) -> None:
    """Add or replace the entry for `file` (keyed by its name) in the pin file, keeping the others. The file is read once, and the
    entry holds only its name, size and sha256. Written to a temporary file and renamed, so a reader never sees half a pin. A
    deliberate step (scripts/pin_heldout_digest.py); the test harness never calls it on the real held-out file."""
    fd = _raw.open(file, os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        digest = _digest_fd(fd, size)
    finally:
        os.close(fd)
    entries = _parse_pin(pin.read_text(encoding="utf-8"), pin) if pin.exists() else {}
    entries[Path(file).name] = (size, digest)
    tmp = pin.with_name(f".{pin.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"files": {n: {"size": z, "sha256": d} for n, (z, d) in sorted(entries.items())}}, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, pin)


def _tracked(file: Path) -> bool:
    """Whether git has `file` in the index or in HEAD (so `git rm`/`git mv` of a committed file still counts). No .git above the
    file: False. With one, only `ls-files --error-unmatch` exit 1 (and no HEAD history) means untracked; git missing (OSError) or
    any other failure raises, so a broken git cannot switch the check off."""
    if not any((d / ".git").exists() for d in (file.resolve().parent, *file.resolve().parent.parents)):
        return False

    def git(*args):
        return subprocess.run(["git", *args], cwd=file.parent, capture_output=True, text=True)
    r = git("ls-files", "--error-unmatch", "--", file.name)
    if r.returncode == 0:
        return True
    if r.returncode != 1:
        raise RuntimeError(f"cannot tell whether git tracks {file} (git ls-files exit {r.returncode}): {r.stderr.strip()}")
    r = git("rev-parse", "-q", "--verify", "HEAD")
    if r.returncode == 1:
        return False   # no commits yet
    if r.returncode != 0:
        raise RuntimeError(f"cannot read git HEAD for {file} (exit {r.returncode}): {r.stderr.strip()}")
    r = git("log", "-1", "--format=%H", "--", file.name)
    if r.returncode != 0:
        raise RuntimeError(f"cannot read git history of {file} (exit {r.returncode}): {r.stderr.strip()}")
    return bool(r.stdout.strip())


def load_pin(pin: Path = PIN) -> Pin:
    """name -> (size, sha256 hex) for every pinned held-out file. Empty when there is no pin file and none was ever committed: the
    copy check is then inert, with one warning per process. Once git tracks the pin, a missing file raises RuntimeError (fails
    closed: deleting the pin must not switch the copy check off). A pin that exists but is malformed raises ValueError."""
    global _WARNED_NO_PIN
    try:
        text = pin.read_text(encoding="utf-8")
    except FileNotFoundError:
        if _tracked(pin):
            raise RuntimeError(f"held-out pin {pin} is missing but git tracks it: restore it (git checkout) or re-run scripts/pin_heldout_digest.py") from None
        if not _WARNED_NO_PIN:
            _WARNED_NO_PIN = True
            log.warning("no held-out pin at %s: a copy of the held-out file under another name is NOT detected; run scripts/pin_heldout_digest.py", pin)
        return {}
    return _parse_pin(text, pin)


def active_pin(pin: Pin, eval_dir: Path = None, *, strict: bool = False) -> Pin:
    """The entries of `pin` whose file still has the pinned size. A STAT-only check (the file is never read). A stale entry (the
    file changed or is gone, so the pin must be re-made) raises RuntimeError when `strict` (the gate), and otherwise is dropped
    with a loud warning, which leaves the copy check inert for that file (a plain test run)."""
    eval_dir = eval_dir or EVAL_DIR
    fresh = {}
    for name, (size, digest) in pin.items():
        try:
            now = os.stat(eval_dir / name).st_size
        except OSError:
            now = None
        if now == size:
            fresh[name] = (size, digest)
            continue
        msg = f"held-out pin for {name} is stale (pinned {size} bytes, file has {now}): run scripts/pin_heldout_digest.py"
        if strict:
            raise RuntimeError(msg)
        log.warning("%s; copies of it are NOT detected until then", msg)
    return fresh


def is_protected(file, eval_dir: Path = None, tune: Path = None, pin: Pin | None = None) -> bool:
    """Whether `file` (a path or an open descriptor) is an answers_* file in the eval directory other than the tuning file, or
    has its bytes. Three checks; the first two only stat, and none opens or reads the protected file:
    - by name, ignoring case (the disk may be case-insensitive), so a file that does not exist counts;
    - by file identity (device and inode, links followed), so a link or another name for it counts;
    - by pinned digest, for a regular file whose size equals a pinned file's: its sha256 is compared with that pin's, so a COPY
      under any name counts. Only the candidate is read, never a protected file. A copy that differs by one byte is a different
      file and is not caught. The pin (name, size and sha256 per held-out file, no rows) is made by
      scripts/pin_heldout_digest.py, re-run whenever a held-out file changes (active_pin checks its size is still current). With
      an empty `pin` (no pin committed yet) this third check is inert; load_pin warns once.
    A directory entry named answers_* (not the tuning file) that cannot be stat'ed, such as a dangling link, makes the answer
    True: the scan cannot be trusted, so it fails closed.

    Where it runs: production has only load_set's use of this, without the pin (the gate script passes heldout=True for
    `--set heldout` alone). The guard that applies it, with the pin, to every open exists only in the test harness
    (tests/conftest.py `heldout_read_guard`).

    shortcut: the harness guard covers builtins.open, io.open, _io.open, Path.open, os.open (also with dir_fd, by re-checking the
    descriptor), io.FileIO, _io.FileIO, io.open_code, os.fdopen, tarfile's bound open, and a subprocess, posix_spawn or os.system
    whose argv names a protected file. It does not cover sqlite3.connect, mmap of a descriptor opened earlier, reads made before the
    fixture installs, a command that builds the name itself (a shell glob or `$(...)`), or anything below Python. Upgrade to an
    OS-level control if one of those becomes a real route."""
    eval_dir, tune = eval_dir or EVAL_DIR, tune or TUNE
    try:
        if isinstance(file, int):
            st, cand = os.fstat(file), file
        elif isinstance(file, (str, bytes, os.PathLike)):
            p = Path(os.fsdecode(file))
            if p.name.lower().startswith("answers_") and p.name.lower() != tune.name.lower() and _same_dir(p.parent, eval_dir):
                return True
            st, cand = os.stat(p), p
        else:
            return False
        with os.scandir(eval_dir) as entries:
            for e in entries:
                if e.name.lower().startswith("answers_") and e.name.lower() != tune.name.lower():
                    try:
                        if _identity(e.stat()) == _identity(st):
                            return True
                    except OSError:
                        return True
        want = [d for size, d in (pin or {}).values() if size == st.st_size > 0]
        return bool(want and stat.S_ISREG(st.st_mode) and _sha256(cand, st.st_size) in want)
    except OSError:
        return False


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def load_set(path: Path, *, heldout: bool = False) -> list[Question]:
    """Read a question file. Any answers_* file in knowledge/eval other than the tuning file needs heldout=True, which only the
    gate script passes, and only for `--set heldout` after its clean-tree check."""
    if not heldout and is_protected(path):
        raise PermissionError("refusing to read a held-out answer file outside the gate")
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(Question.model_validate(json.loads(line)))
        except ValueError as e:   # json errors and pydantic's ValidationError are both ValueErrors
            raise ValueError(f"{path.name} line {n}: {e}") from None
    return out


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def runs(text: str, n: int) -> set[tuple[str, ...]]:
    w = words(text)
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


def shares_run(a: str, b: str, n: int) -> bool:
    return bool(runs(a, n) & runs(b, n))


def section_text(doc_id: str, heading: str, docs_dir: Path = DOCS) -> str:
    """The text under one heading, up to the next heading of any level. KeyError if the document has no such heading."""
    lines = (docs_dir / f"{doc_id}.md").read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if re.fullmatch(r"#{1,6}\s+" + re.escape(heading), line.strip())), None)
    if start is None:
        raise KeyError(f"{doc_id}: no heading {heading!r}")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("#")), len(lines))
    return "\n".join(lines[start + 1:end])


def label_problems(q: Question, docs_dir: Path = DOCS) -> list[str]:
    """Why a question's labels do not point at real text; empty when they do."""
    if q.kind in UNANSWERABLE:
        bad = [] if q.docs == [] and q.must_contain == [] and q.why else ["an unanswerable question needs why, and no docs or must_contain"]
        if q.kind == "near_miss" and not (q.near_doc and (docs_dir / f"{q.near_doc}.md").is_file()):
            bad.append(f"near_doc {q.near_doc!r} is not a document")
        return bad
    if len(q.docs) != 1 or not q.section or not q.must_contain or q.why or q.near_doc:
        return ["an answerable question needs one doc, a section and must_contain, and no why or near_doc"]
    try:
        text = section_text(q.docs[0], q.section, docs_dir).lower()
    except (KeyError, OSError) as e:
        return [str(e)]
    return [f"{s!r} is not in {q.docs[0]} > {q.section}" for s in q.must_contain if s.lower() not in text]
