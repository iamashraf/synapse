"""The document quarantine: uploads wait in the drafts folder, which the corpus loader never reads, until an admin approves them.

Approve moves one parsed file into the approved folder (the loader reads it as well as the bank's own folder) and the
service rebuilds its index. The file name is the document's id, so it must match NAME; nothing else from the client
reaches the file system. Parsing runs in a child process under a timeout (docjob).
"""
import base64
import binascii
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path

from synapse.guard import mask_display
from synapse.knowledge import passages

MAX_UPLOAD = 2_000_000   # decoded bytes; docparse.MAX_BYTES (10 MB) is the library's own wider cap
STEM = r"[a-z][a-z0-9-]{0,40}"
NAME = re.compile(rf"({STEM})\.(pdf|docx|md|txt)")   # the stem is the document id and the id the passages cite
PARSE_TIMEOUT = 30.0
PREVIEW = 600
MAX_DOCS = 500   # drafts + approved: a full quarantine refuses the next upload
PENDING = "draft"   # the approved_by of a draft; the loader never sees a draft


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
    def __init__(self, bank: Path, drafts: Path, approved: Path):
        self.bank, self.drafts, self.approved = Path(bank), Path(drafts), Path(approved)
        self._lock = threading.Lock()

    def _find(self, doc_id: str) -> tuple[str, Path] | None:
        if not re.fullmatch(STEM, doc_id):
            return None
        for status, root in (("draft", self.drafts), ("approved", self.approved), ("approved", self.bank)):
            if (root / f"{doc_id}.md").is_file():
                return status, root / f"{doc_id}.md"
        return None

    def list(self) -> list[dict]:
        rows = []
        for status, root, builtin in (("draft", self.drafts, False), ("approved", self.approved, False), ("approved", self.bank, True)):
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
        return m | {"status": found[0], "builtin": found[1].parent == self.bank}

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
            if any((r / f"{stem}.md").exists() for r in (self.bank, self.approved, self.drafts)):
                raise DocRefused("already exists")
            if len(list(self.drafts.glob("*.md"))) + len(list(self.approved.glob("*.md"))) >= MAX_DOCS:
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
            if any((r / f"{doc_id}.md").exists() for r in (self.bank, self.approved)):
                raise DocRefused("already exists")
            text = found[1].read_text(encoding="utf-8").replace(f"approved_by: {PENDING}\n", f"approved_by: {approver}\n", 1)
            self.approved.mkdir(parents=True, exist_ok=True, mode=0o700)
            dest, tmp = self.approved / f"{doc_id}.md", self.approved / f".{doc_id}.approve"
            try:
                tmp.write_text(text, encoding="utf-8")
                passages._parse(tmp)
                os.replace(tmp, dest)
                try:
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

    def reject(self, doc_id: str) -> None:
        with self._lock:
            found = self._find(doc_id)
            if found is None or found[0] != "draft":
                raise DocRefused("not found")
            found[1].unlink()


REFUSALS = {"unsupported type", "too large", "too many pages", "encrypted", "corrupt", "archive too large", "already exists", "invalid document", "invalid name"}
