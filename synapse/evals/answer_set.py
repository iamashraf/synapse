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


def _sha256(source, size: int) -> str:
    """sha256 (hex) of the first `size` bytes of a regular file, given a path or a descriptor. Reads with pread (no seek)."""
    fd = source if isinstance(source, int) else _raw.open(source, os.O_RDONLY)
    try:
        h, off = hashlib.sha256(), 0
        while off < size and (chunk := os.pread(fd, min(1 << 20, size - off), off)):
            h.update(chunk)
            off += len(chunk)
        return h.hexdigest()
    finally:
        if not isinstance(source, int):
            os.close(fd)


def write_pin(file: Path, pin: Path = PIN) -> None:
    """Write the pin for `file`: its size and sha256, nothing else. A deliberate step (scripts/pin_heldout_digest.py); the
    test harness never calls it on the real held-out file."""
    size = os.stat(file).st_size
    pin.write_text(json.dumps({"size": size, "sha256": _sha256(file, size)}) + "\n", encoding="utf-8")


def load_pin(pin: Path = PIN) -> tuple[int, str] | None:
    """(size, sha256 hex) from the pin file. None when there is no pin: the copy check is then inert, with one warning per
    process. A pin that exists but is malformed raises ValueError."""
    global _WARNED_NO_PIN
    try:
        text = pin.read_text(encoding="utf-8")
    except FileNotFoundError:
        if not _WARNED_NO_PIN:
            _WARNED_NO_PIN = True
            log.warning("no held-out pin at %s: a copy of the held-out file under another name is NOT detected; run scripts/pin_heldout_digest.py", pin)
        return None
    try:
        d = json.loads(text)
        size, digest = d["size"], d["sha256"]
        if type(size) is not int or size < 0 or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError(f"malformed held-out pin {pin}: expected {{\"size\": int, \"sha256\": 64 hex}}") from None
    return size, digest


def is_protected(file, eval_dir: Path = None, tune: Path = None, pin: tuple[int, str] | None = None) -> bool:
    """Whether `file` (a path or an open descriptor) is an answers_* file in the eval directory other than the tuning file, or
    has its bytes. Three checks; the first two only stat, and none opens or reads the protected file:
    - by name, ignoring case (the disk may be case-insensitive), so a file that does not exist counts;
    - by file identity (device and inode, links followed), so a link or another name for it counts;
    - by pinned digest, for a regular file whose size equals the pin's: its sha256 is compared with the pin's, so a COPY under
      any name counts. Only the candidate is read, never the protected file. A copy that differs by one byte is a different
      file and is not caught. The pin (size and sha256, no rows) is made by scripts/pin_heldout_digest.py, re-run whenever the
      held-out file changes. With `pin=None` (no pin file yet) this third check is inert; load_pin warns once.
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
        return bool(pin and st.st_size == pin[0] > 0 and stat.S_ISREG(st.st_mode) and _sha256(cand, st.st_size) == pin[1])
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
