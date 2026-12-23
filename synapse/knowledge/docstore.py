"""The document quarantine: uploads wait in the drafts folder until an admin approves them.

Approve moves one parsed file into the approved folder. That folder is Synapse's approved set: Synapse never searches it. The sync engine
sends it to providers that take documents (docs/tech/ground-provider.md, Document sync). The file name is the document's id, so it must
match NAME; nothing else from the client reaches the file system. Parsing runs in a child process under a timeout (docjob).

Withdraw moves an approved file into the withdrawn folder beside a who-and-when sidecar. There is no way back: the name stays taken.

Approve with `supersedes` makes the draft a new edition: the old upload is withdrawn in the same step, under the same lock,
and its sidecar names the edition that replaced it.
"""
import base64
import binascii
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
from datetime import date, datetime, timezone
from pathlib import Path

from synapse.guard import mask_display
from synapse.knowledge import passages
from synapse.knowledge.ground.ingest_wire import body_of, text_sha256

MAX_UPLOAD = 2_000_000   # decoded bytes; docparse.MAX_BYTES (10 MB) is the library's own wider cap
STEM = r"[a-z][a-z0-9-]{0,40}"
NAME = re.compile(rf"({STEM})\.(pdf|docx|md|txt)")   # the stem is the document id and the id the passages cite
PARSE_TIMEOUT = 30.0
PREVIEW = 600
MAX_DOCS = 500   # drafts + approved + withdrawn: a full store refuses the next upload
PENDING = "draft"   # the approved_by of a draft; a draft never leaves drafts/ with it
SIDECAR = ".withdrawn.json"
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


log = logging.getLogger("synapse.knowledge")


def _write_synced(path: Path, text: str, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _sync_dirs(*dirs: Path) -> None:
    """A rename is durable only once its folder is synced."""
    for d in dirs:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _drop_sidecar(side: Path, doc_id: str) -> None:
    """Rollback cleanup that never raises: a sidecar left beside an approved file is ignored, and recover() drops it at startup."""
    try:
        side.unlink(missing_ok=True)
    except OSError:
        log.error("document withdraw sidecar left id=%s", doc_id)


class DocRefused(ValueError):
    """.reason is a fixed string; the route answers with it and nothing else."""
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _tags(meta: dict) -> list[str]:
    return sorted(set(meta.get("tags", "").replace(",", " ").split()))


def _preview(body: str) -> str:
    """Mask, then cut: a cut first could leave "2025" of a card as a plain year. Only a window 4x the preview is masked, so the cost
    is bounded; a number straddling the window edge starts past the cut, and a run reaching from before the cut to past the edge
    still holds 4+ digits inside the window, so it is withheld. A placeholder the cut splits ("[numb") is dropped whole.
    """
    text = mask_display(body.strip()[:PREVIEW * 4], years=True)[:PREVIEW]
    return text[:text.rfind("[")] if text.rfind("[") > text.rfind("]") else text


def _meta(path: Path) -> dict:
    meta, title, sections = passages.parse(path)
    body = body_of(path.read_text(encoding="utf-8"))
    return {"id": path.stem, "title": mask_display(title, years=True), "audience": meta["audience"], "effective_date": meta["effective_date"], "tags": _tags(meta),
            "approved_by": meta["approved_by"], "chars": len(body), "sha256": text_sha256(body),
            "sections": len(sections), "preview": _preview(body)}


class DocStore:
    def __init__(self, bank: Path, drafts: Path, approved: Path, withdrawn: Path):
        self.bank, self.drafts, self.approved, self.withdrawn = Path(bank), Path(drafts), Path(approved), Path(withdrawn)
        self.lock = threading.RLock()   # reentrant: a route holds it across approve() and sync.note(); the first sync attempt runs after it is released

    def recover(self) -> None:
        """At startup, before any document request: a sidecar without its moved file is a withdraw that never reached the move
        (or was rolled back); drop it. If it names an edition that is already approved, the edition's commit happened: finish the move."""
        with self.lock:
            for p in self.withdrawn.glob(f"*{SIDECAR}") if self.withdrawn.is_dir() else []:
                doc_id = p.name.removesuffix(SIDECAR)
                new = self.withdrawal(doc_id)["superseded_by"]
                edition_live = bool(new) and (self.approved / f"{new}.md").is_file()
                if (self.withdrawn / f"{doc_id}.md").is_file():
                    if edition_live:   # a crash after both moves, before the draft's unlink: the edition must not also read as a draft
                        (self.drafts / f"{new}.md").unlink(missing_ok=True)
                    continue
                if edition_live and re.fullmatch(STEM, doc_id) and (self.approved / f"{doc_id}.md").is_file():
                    os.replace(self.approved / f"{doc_id}.md", self.withdrawn / f"{doc_id}.md")
                    (self.drafts / f"{new}.md").unlink(missing_ok=True)   # the edition's draft, left by the crash
                    _sync_dirs(self.withdrawn, self.approved)
                    log.warning("document edition finished at startup id=%s supersedes=%s", new, doc_id)
                else:
                    p.unlink(missing_ok=True)
            for p in self.withdrawn.glob(".*.withdrawn.tmp") if self.withdrawn.is_dir() else []:
                p.unlink(missing_ok=True)

    def withdrawal(self, doc_id: str) -> dict:
        """Who and when from the sidecar; null for any field that is missing or not in shape."""
        try:
            raw = json.loads((self.withdrawn / f"{doc_id}{SIDECAR}").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        by, at, new = (raw.get("withdrawn_by"), raw.get("withdrawn_at"), raw.get("superseded_by")) if isinstance(raw, dict) else (None, None, None)
        return {"withdrawn_by": by if isinstance(by, str) and passages.APPROVER.fullmatch(by) else None,
                "withdrawn_at": at if isinstance(at, str) and STAMP.fullmatch(at) else None,
                "superseded_by": new if isinstance(new, str) and re.fullmatch(STEM, new) else None}

    def _find(self, doc_id: str) -> tuple[str, Path] | None:
        if not re.fullmatch(STEM, doc_id):
            return None
        for status, root in (("draft", self.drafts), ("approved", self.approved), ("approved", self.bank), ("withdrawn", self.withdrawn)):
            if (root / f"{doc_id}.md").is_file():
                return status, root / f"{doc_id}.md"
        return None

    def approved_file(self, doc_id: str) -> Path | None:
        """The file of an approved document (an upload or the bank's own), None for a draft, a withdrawn or an unknown id."""
        found = self._find(doc_id)
        return found[1] if found and found[0] == "approved" else None

    def superseded_file(self, doc_id: str) -> Path | None:
        """The file of an edition a newer one replaced (its withdrawal sidecar names the successor), None for any other id. A plain withdrawal has none."""
        found = self._find(doc_id)
        return found[1] if found and found[0] == "withdrawn" and self.withdrawal(doc_id)["superseded_by"] else None

    def list(self) -> list[dict]:
        rows = []
        for status, root, builtin in (("draft", self.drafts, False), ("approved", self.approved, False), ("approved", self.bank, True),
                                      ("withdrawn", self.withdrawn, False)):
            for p in passages.document_paths(root) if root.is_dir() else []:
                try:
                    m = _meta(p)
                except (ValueError, OSError, UnicodeDecodeError):
                    continue   # an unreadable file is not listed, never echoed
                rows.append({k: m[k] for k in ("id", "title", "audience", "effective_date", "tags", "chars", "sha256")} | {"status": status, "builtin": builtin}
                            | ({"superseded": True} if status == "withdrawn" and self.withdrawal(p.stem)["superseded_by"] else {}))   # replaced by a newer edition, not just withdrawn
        return rows

    def get(self, doc_id: str) -> dict:
        found = self._find(doc_id)
        if found is None:
            raise DocRefused("not found")
        try:
            m = _meta(found[1])
        except (ValueError, OSError, UnicodeDecodeError):
            raise DocRefused("not found") from None
        who = self.withdrawal(doc_id) if found[0] == "withdrawn" else {"withdrawn_by": None, "withdrawn_at": None, "superseded_by": None}
        return m | {"status": found[0], "builtin": found[1].parent == self.bank} | who

    def upload(self, filename: str, content_b64: str, audience: str, today: date, tags: tuple[str, ...] = ()) -> dict:
        m = NAME.fullmatch(filename) if isinstance(filename, str) else None
        if m is None:
            raise DocRefused("invalid name")
        if not all(t in passages.DOMAIN_TAGS for t in tags):   # each tag becomes front matter text: only the closed set, never a newline
            raise DocRefused("invalid document")
        if len(content_b64) > MAX_UPLOAD * 4 // 3 + 8:
            raise DocRefused("too large")
        try:
            data = base64.b64decode(content_b64, validate=True)
        except (binascii.Error, ValueError):
            raise DocRefused("corrupt") from None
        if len(data) > MAX_UPLOAD:
            raise DocRefused("too large")
        stem, ext = m.groups()
        with self.lock:
            if any((r / f"{stem}.md").exists() for r in (self.bank, self.approved, self.drafts, self.withdrawn)):   # a withdrawn name is never reused
                raise DocRefused("already exists")
            if sum(len(list(r.glob("*.md"))) for r in (self.drafts, self.approved, self.withdrawn)) >= MAX_DOCS:
                raise DocRefused("too many documents")
            self.drafts.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(prefix="ingest-", dir=self.drafts) as tmp:   # a server-made name; the client's name is only the file stem
                src = Path(tmp) / f"{stem}.{ext}"
                src.write_bytes(data)
                try:
                    r = subprocess.run([sys.executable, "-m", "synapse.knowledge.docjob", str(src), str(self.drafts), audience, PENDING, today.isoformat(), ", ".join(sorted(set(tags)))],
                                       cwd=tmp, env={"PYTHONPATH": str(Path(passages.__file__).parents[2]), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
                                       capture_output=True, timeout=PARSE_TIMEOUT, text=True)
                except subprocess.TimeoutExpired:
                    (self.drafts / f".{stem}.ingest").unlink(missing_ok=True)   # the killed child's half file
                    raise DocRefused("timeout") from None
            if r.returncode == 2:
                raise DocRefused(r.stdout.strip() if r.stdout.strip() in REFUSALS else "invalid document")
            if r.returncode != 0:
                raise DocRefused("invalid document")
            out = self.drafts / f"{stem}.md"
            return {**_meta(out), "status": "draft", "builtin": False, "upload_sha256": hashlib.sha256(data).hexdigest(), "upload_bytes": len(data)}

    def approve(self, doc_id: str, approver: str, supersedes: str | None = None) -> dict:
        """Move the draft into the approved folder as `approver`; if a step fails the draft stays and nothing is approved.

        With `supersedes` (an approved upload) the draft is its new edition: under the same lock, the old file's sidecar (naming the
        edition) is written, then the edition is approved (the commit point), then the old file moves to withdrawn/, then the folders sync.
        A crash between the last two moves is finished by recover(). If the old file's move or the sync fails, both moves are undone.
        If the old file cannot move back, the edition stays complete on disk and the answer is `rollback failed`."""
        if not re.fullmatch(passages.APPROVER, approver) or approver == PENDING:
            raise DocRefused("invalid document")
        if supersedes is not None and not (isinstance(supersedes, str) and re.fullmatch(STEM, supersedes)):
            raise DocRefused("not found")
        with self.lock:
            found = self._find(doc_id)
            if found is None or found[0] != "draft":
                raise DocRefused("not found")
            if any((r / f"{doc_id}.md").exists() for r in (self.bank, self.approved, self.withdrawn)):
                raise DocRefused("already exists")
            if supersedes is not None:
                if not (self.approved / f"{supersedes}.md").is_file():   # bank, draft (itself too), withdrawn and missing look the same
                    raise DocRefused("not found")
                self._check_unused(supersedes)
            text = found[1].read_text(encoding="utf-8").replace(f"approved_by: {PENDING}\n", f"approved_by: {approver}\n", 1)
            self.approved.mkdir(parents=True, exist_ok=True, mode=0o700)
            dest, tmp = self.approved / f"{doc_id}.md", self.approved / f".{doc_id}.approve"
            old, gone = (self.approved / f"{supersedes}.md", self.withdrawn / f"{supersedes}.md") if supersedes else (None, None)
            side, stmp = (self.withdrawn / f"{supersedes}{SIDECAR}", self.withdrawn / f".{supersedes}.withdrawn.tmp") if supersedes else (None, None)
            moved = False
            # under the lock and after recover(), a sidecar whose file never moved is always stale (a rollback whose cleanup failed):
            # if it names this draft, recover() would finish that abandoned edition once this draft is approved, so it goes first
            stale = [p for p in (self.withdrawn.glob(f"*{SIDECAR}") if self.withdrawn.is_dir() else [])
                     if not (self.withdrawn / f"{p.name.removesuffix(SIDECAR)}.md").is_file()]
            try:
                _write_synced(tmp, text, 0o644)
                passages.parse(tmp)
                for p in stale:
                    p.unlink()
                if stale:
                    _sync_dirs(self.withdrawn)
                if supersedes:
                    self.withdrawn.mkdir(parents=True, exist_ok=True, mode=0o700)
                    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    _write_synced(stmp, json.dumps({"withdrawn_by": approver, "withdrawn_at": at, "superseded_by": doc_id}), 0o600)
                    os.replace(stmp, side)
                    _sync_dirs(self.withdrawn)   # the sidecar is durable before the edition is: recover() needs it to finish the move
                os.replace(tmp, dest)
                try:
                    if supersedes:
                        os.replace(old, gone)
                        moved = True
                    _sync_dirs(self.approved, *([self.withdrawn] if supersedes else []))
                except BaseException:
                    if moved:   # the old file first: a crash after this and before the unlink below leaves both approved, never neither
                        try:
                            os.replace(gone, old)
                        except OSError:   # the edition stays complete on disk; its draft must not read as a second, unapproved copy
                            found[1].unlink(missing_ok=True)
                            raise DocRefused("rollback failed") from None
                        moved = False
                    dest.unlink(missing_ok=True)
                    raise
            except DocRefused:
                raise
            except Exception:
                if side and not moved:   # nothing moved, or the move back succeeded
                    _drop_sidecar(side, supersedes)
                raise DocRefused("write failed") from None
            finally:
                tmp.unlink(missing_ok=True)
                if stmp:
                    stmp.unlink(missing_ok=True)
            try:
                found[1].unlink(missing_ok=True)
            except OSError:   # approved and live; a draft left behind is listed again and a second approve answers already exists
                pass
            return {**_meta(dest), "status": "approved", "builtin": False}

    def _check_unused(self, doc_id: str) -> None:
        for p in [*passages.document_paths(self.bank), *passages.document_paths(self.approved), *passages.document_paths(self.drafts)]:
            try:
                meta = passages.parse(p)[0]
            except (ValueError, OSError, UnicodeDecodeError):
                continue   # an unreadable file is not a reference
            if p.stem != doc_id and meta.get("superseded_by") == doc_id:
                raise DocRefused("in use")   # a dangling superseded_by: a draft naming it could never be approved

    def withdraw(self, doc_id: str, by: str) -> dict:
        """Move an approved upload into the withdrawn folder as `by`; if a step fails it stays approved.

        Order: the sidecar, then the move (the commit point: one rename in the volume), then the folders sync. A crash before the move
        leaves a sidecar that recover() drops; a crash after it leaves the document withdrawn.
        If the sync fails the move is undone; if the move back fails too, the file stays withdrawn and the answer is `rollback failed`."""
        if not isinstance(by, str) or not passages.APPROVER.fullmatch(by):
            raise DocRefused("invalid document")
        with self.lock:
            if not re.fullmatch(STEM, doc_id) or not (self.approved / f"{doc_id}.md").is_file():   # a draft, a bank document and a missing one look the same
                raise DocRefused("not found")   # checked directly, not by _find: a leftover draft of a live document must not hide it
            self._check_unused(doc_id)
            src, dest = self.approved / f"{doc_id}.md", self.withdrawn / f"{doc_id}.md"
            side, tmp = self.withdrawn / f"{doc_id}{SIDECAR}", self.withdrawn / f".{doc_id}.withdrawn.tmp"
            at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rolled_back = False
            try:
                self.withdrawn.mkdir(parents=True, exist_ok=True, mode=0o700)
                _write_synced(tmp, json.dumps({"withdrawn_by": by, "withdrawn_at": at}), 0o600)
                os.replace(tmp, side)
                os.replace(src, dest)
                try:
                    _sync_dirs(self.withdrawn, self.approved)
                except BaseException:
                    try:
                        os.replace(dest, src)
                    except OSError:   # the file stays withdrawn with its sidecar
                        raise DocRefused("rollback failed") from None
                    rolled_back = True
                    _drop_sidecar(side, doc_id)
                    _sync_dirs(self.withdrawn, self.approved)
                    raise
            except DocRefused:
                raise
            except Exception:
                if not dest.exists() and not rolled_back:   # a failure before the move; the rollback has done its own cleanup
                    _drop_sidecar(side, doc_id)
                raise DocRefused("write failed") from None
            finally:
                tmp.unlink(missing_ok=True)
            try:
                m = _meta(dest)
            except (ValueError, OSError, UnicodeDecodeError):   # withdrawn already: answer with what is known
                log.error("document withdrawn but not readable id=%s", doc_id)
                m = {"id": doc_id}
            return {**m, "status": "withdrawn", "builtin": False, "withdrawn_by": by, "withdrawn_at": at, "superseded_by": None}

    def reject(self, doc_id: str) -> None:
        with self.lock:
            found = self._find(doc_id)
            if found is None or found[0] != "draft":
                raise DocRefused("not found")
            found[1].unlink()


REFUSALS = {"unsupported type", "too large", "too many pages", "encrypted", "corrupt", "archive too large", "already exists", "invalid document", "invalid name"}
