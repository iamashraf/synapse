"""The document quarantine: uploads wait in the drafts folder, which the corpus loader never reads, until an admin approves them.

Approve moves one parsed file into the approved folder (the loader reads it as well as the bank's own folder) and the
service rebuilds its index. The file name is the document's id, so it must match NAME; nothing else from the client
reaches the file system. Parsing runs in a child process under a timeout (docjob).

Withdraw moves an approved file into the withdrawn folder, which the loader never reads, beside a who-and-when sidecar
(docs/decisions/0078-document-withdrawal.md). There is no way back: the name stays taken.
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

MAX_UPLOAD = 2_000_000   # decoded bytes; docparse.MAX_BYTES (10 MB) is the library's own wider cap
STEM = r"[a-z][a-z0-9-]{0,40}"
NAME = re.compile(rf"({STEM})\.(pdf|docx|md|txt)")   # the stem is the document id and the id the passages cite
PARSE_TIMEOUT = 30.0
PREVIEW = 600
MAX_DOCS = 500   # drafts + approved + withdrawn: a full store refuses the next upload
PENDING = "draft"   # the approved_by of a draft; the loader never sees a draft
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


def _meta(path: Path) -> dict:
    meta, title, sections = passages._parse(path)
    body = path.read_text(encoding="utf-8").split("---\n", 2)[2]
    return {"id": path.stem, "title": mask_display(title), "audience": meta["audience"], "effective_date": meta["effective_date"],
            "approved_by": meta["approved_by"], "chars": len(body), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "sections": len(sections), "preview": mask_display(body.strip()[:PREVIEW])}


class DocStore:
    def __init__(self, bank: Path, drafts: Path, approved: Path, withdrawn: Path):
        self.bank, self.drafts, self.approved, self.withdrawn = Path(bank), Path(drafts), Path(approved), Path(withdrawn)
        self._lock = threading.Lock()

    def recover(self) -> None:
        """At startup: a sidecar without its moved file is a withdraw that never reached the move (or was rolled back); drop it."""
        with self._lock:
            for p in self.withdrawn.glob(f"*{SIDECAR}") if self.withdrawn.is_dir() else []:
                if not (self.withdrawn / f"{p.name.removesuffix(SIDECAR)}.md").is_file():
                    p.unlink(missing_ok=True)
            for p in self.withdrawn.glob(".*.withdrawn.tmp") if self.withdrawn.is_dir() else []:
                p.unlink(missing_ok=True)

    def _withdrawal(self, doc_id: str) -> dict:
        """Who and when from the sidecar; null for any field that is missing or not in shape."""
        try:
            raw = json.loads((self.withdrawn / f"{doc_id}{SIDECAR}").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        by, at = (raw.get("withdrawn_by"), raw.get("withdrawn_at")) if isinstance(raw, dict) else (None, None)
        return {"withdrawn_by": by if isinstance(by, str) and passages._APPROVER.fullmatch(by) else None,
                "withdrawn_at": at if isinstance(at, str) and STAMP.fullmatch(at) else None}

    def _find(self, doc_id: str) -> tuple[str, Path] | None:
        if not re.fullmatch(STEM, doc_id):
            return None
        for status, root in (("draft", self.drafts), ("approved", self.approved), ("approved", self.bank), ("withdrawn", self.withdrawn)):
            if (root / f"{doc_id}.md").is_file():
                return status, root / f"{doc_id}.md"
        return None

    def list(self) -> list[dict]:
        rows = []
        for status, root, builtin in (("draft", self.drafts, False), ("approved", self.approved, False), ("approved", self.bank, True),
                                      ("withdrawn", self.withdrawn, False)):
            for p in passages.document_paths(root) if root.is_dir() else []:
                try:
                    m = _meta(p)
                except (ValueError, OSError, UnicodeDecodeError):
                    continue   # an unreadable file is not listed, never echoed
                rows.append({k: m[k] for k in ("id", "title", "audience", "effective_date", "chars", "sha256")} | {"status": status, "builtin": builtin})
        return rows

    def get(self, doc_id: str) -> dict:
        found = self._find(doc_id)
        if found is None:
            raise DocRefused("not found")
        try:
            m = _meta(found[1])
        except (ValueError, OSError, UnicodeDecodeError):
            raise DocRefused("not found") from None
        who = self._withdrawal(doc_id) if found[0] == "withdrawn" else {"withdrawn_by": None, "withdrawn_at": None}
        return m | {"status": found[0], "builtin": found[1].parent == self.bank} | who

    def upload(self, filename: str, content_b64: str, audience: str, today: date) -> dict:
        m = NAME.fullmatch(filename) if isinstance(filename, str) else None
        if m is None:
            raise DocRefused("invalid name")
        if len(content_b64) > MAX_UPLOAD * 4 // 3 + 8:
            raise DocRefused("too large")
        try:
            data = base64.b64decode(content_b64, validate=True)
        except (binascii.Error, ValueError):
            raise DocRefused("corrupt") from None
        if len(data) > MAX_UPLOAD:
            raise DocRefused("too large")
        stem, ext = m.groups()
        with self._lock:
            if any((r / f"{stem}.md").exists() for r in (self.bank, self.approved, self.drafts, self.withdrawn)):   # a withdrawn name is never reused
                raise DocRefused("already exists")
            if sum(len(list(r.glob("*.md"))) for r in (self.drafts, self.approved, self.withdrawn)) >= MAX_DOCS:
                raise DocRefused("too many documents")
            self.drafts.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(prefix="ingest-", dir=self.drafts) as tmp:   # a server-made name; the client's name is only the file stem
                src = Path(tmp) / f"{stem}.{ext}"
                src.write_bytes(data)
                try:
                    r = subprocess.run([sys.executable, "-m", "synapse.knowledge.docjob", str(src), str(self.drafts), audience, PENDING, today.isoformat()],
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

    def approve(self, doc_id: str, approver: str, rebuild) -> dict:
        """Move the draft into the approved folder as `approver` and rebuild the index; if the rebuild fails the draft stays and nothing is approved."""
        if not re.fullmatch(passages._APPROVER, approver) or approver == PENDING:
            raise DocRefused("invalid document")
        with self._lock:
            found = self._find(doc_id)
            if found is None or found[0] != "draft":
                raise DocRefused("not found")
            if any((r / f"{doc_id}.md").exists() for r in (self.bank, self.approved, self.withdrawn)):
                raise DocRefused("already exists")
            text = found[1].read_text(encoding="utf-8").replace(f"approved_by: {PENDING}\n", f"approved_by: {approver}\n", 1)
            self.approved.mkdir(parents=True, exist_ok=True, mode=0o700)
            dest, tmp = self.approved / f"{doc_id}.md", self.approved / f".{doc_id}.approve"
            try:
                _write_synced(tmp, text, 0o666)   # write_text's mode: the umask decides, as before
                passages._parse(tmp)
                os.replace(tmp, dest)
                try:
                    _sync_dirs(self.approved)
                    rebuild()
                except BaseException:
                    dest.unlink(missing_ok=True)
                    raise
            except Exception:
                raise DocRefused("write failed") from None
            finally:
                tmp.unlink(missing_ok=True)
            try:
                found[1].unlink(missing_ok=True)
            except OSError:   # approved and live; a draft left behind is listed again and a second approve answers already exists
                pass
            return {**_meta(dest), "status": "approved", "builtin": False}

    def withdraw(self, doc_id: str, by: str, rebuild) -> dict:
        """Move an approved upload into the withdrawn folder as `by` and rebuild the index; if the rebuild fails it stays approved.

        Order: the sidecar, then the move (the commit point: one rename in the volume), then the rebuild. A crash before the move
        leaves a sidecar that recover() drops; a crash after it leaves a withdrawn document the startup index never loads.
        If the rebuild fails and the move back fails too, the file stays withdrawn and the answer is `rollback failed`: the caller
        must then drop the document from its live index."""
        if not isinstance(by, str) or not passages._APPROVER.fullmatch(by):
            raise DocRefused("invalid document")
        with self._lock:
            if not re.fullmatch(STEM, doc_id) or not (self.approved / f"{doc_id}.md").is_file():   # a draft, a bank document and a missing one look the same
                raise DocRefused("not found")   # checked directly, not by _find: a leftover draft of a live document must not hide it
            for p in [*passages.document_paths(self.bank), *passages.document_paths(self.approved), *passages.document_paths(self.drafts)]:
                try:
                    meta = passages._parse(p)[0]
                except (ValueError, OSError, UnicodeDecodeError):
                    continue   # an unreadable file is not a reference; the rebuild still refuses it
                if p.stem != doc_id and meta.get("superseded_by") == doc_id:
                    raise DocRefused("in use")   # the rebuild would refuse a dangling superseded_by, and a draft naming it could never be approved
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
                    rebuild()
                except BaseException:
                    try:
                        os.replace(dest, src)
                    except OSError:   # the file stays withdrawn with its sidecar; a restart never loads it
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
            except (ValueError, OSError, UnicodeDecodeError):   # withdrawn and out of the index already: answer with what is known
                log.error("document withdrawn but not readable id=%s", doc_id)
                m = {"id": doc_id}
            return {**m, "status": "withdrawn", "builtin": False, "withdrawn_by": by, "withdrawn_at": at}

    def reject(self, doc_id: str) -> None:
        with self._lock:
            found = self._find(doc_id)
            if found is None or found[0] != "draft":
                raise DocRefused("not found")
            found[1].unlink()


REFUSALS = {"unsupported type", "too large", "too many pages", "encrypted", "corrupt", "archive too large", "already exists", "invalid document", "invalid name"}
