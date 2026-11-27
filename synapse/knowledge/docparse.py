"""Turn a .pdf, .docx, .md or .txt file into the Markdown the corpus loader reads, offline and bounded.

Headings become '#' lines. A table becomes one line per row, "Header: value | Header: value", so a passage cut
anywhere still says what each cell is. Any refusal raises IngestRefused before a file is written; the audit row
carries a hash and a reason, never the file's text.
"""
import hashlib
import io
import os
import re
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

from synapse.audit.row import AuditEvent, SubjectRef
from synapse.knowledge import passages

MAX_BYTES = 10_000_000       # the file on disk
MAX_PAGES = 200              # PDF pages
MAX_TEXT = 2_000_000         # extracted characters, any format
MAX_UNZIPPED = 20_000_000    # docx: the part we read, and the sum of all parts
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_CELLS = re.compile(r"\s{2,}")
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f\x80-\x9f\u200b-\u200f\u2028-\u202e\u2060\u2066-\u2069\ufeff]")   # C0 except \t \n, DEL, C1, zero-width, line/para separators, bidi
_HEADING_STYLE = re.compile(r"(?:Heading|heading)\s?([1-5])")


class IngestRefused(ValueError):
    """.reason is one of the audit reasons registered for knowledge.ingest."""
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _rows(table: list[list[str]]) -> list[str]:
    head, *body = table
    return [" | ".join(f"{h}: {c}" for h, c in zip(head, row, strict=False) if c) for row in body] if body else [" | ".join(head)]


def _docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            if any(i.flag_bits & 0x1 for i in infos):
                raise IngestRefused("encrypted")   # a password-protected member
            if sum(i.file_size for i in infos) > MAX_UNZIPPED:   # the zip-bomb guard; sizes in the header can lie, so the read below is bounded too
                raise IngestRefused("archive too large")
            with z.open("word/document.xml") as f:
                xml = f.read(MAX_UNZIPPED + 1)
    except zipfile.BadZipFile:
        raise IngestRefused("encrypted" if data[:4] == b"\xd0\xcf\x11\xe0" else "corrupt") from None   # an encrypted .docx is an OLE file
    except (KeyError, RuntimeError, NotImplementedError, zlib.error, EOFError, OSError, zipfile.LargeZipFile):   # missing part, bad deflate, method 99, truncated
        raise IngestRefused("corrupt") from None
    if len(xml) > MAX_UNZIPPED:
        raise IngestRefused("archive too large")
    if b"\x00" in xml:   # UTF-16/32 would hide the DOCTYPE bytes from the check below
        raise IngestRefused("corrupt")
    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:   # no entity tricks
        raise IngestRefused("corrupt")
    try:
        body = ElementTree.fromstring(xml).find(f"{W}body")
    except ElementTree.ParseError:
        raise IngestRefused("corrupt") from None
    if body is None:
        raise IngestRefused("corrupt")

    def text(p) -> str:
        return " ".join("".join(t.text or "" if t.tag == f"{W}t" else " " for t in p.iter() if t.tag in (f"{W}t", f"{W}tab", f"{W}br")).split())

    out: list[str] = []
    for el in body:
        if el.tag == f"{W}p":
            style = el.find(f"{W}pPr/{W}pStyle")
            style = style.get(f"{W}val", "") if style is not None else ""
            t = text(el)
            if not t:
                continue
            m = _HEADING_STYLE.fullmatch(style)
            out.append("# " + t if style == "Title" else "#" * (int(m[1]) + 1) + " " + t if m else
                       "- " + t if el.find(f"{W}pPr/{W}numPr") is not None else t)
        elif el.tag == f"{W}tbl":
            table = [[text(tc) for tc in tr.findall(f"{W}tc")] for tr in el.findall(f"{W}tr")]
            out += _rows([r for r in table if any(r)]) if any(any(r) for r in table) else []
    return "\n\n".join(out)


def _pdf(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise IngestRefused("encrypted")
        if len(reader.pages) > MAX_PAGES:
            raise IngestRefused("too many pages")
        lines: list[str] = []
        for page in reader.pages:
            lines += page.extract_text(extraction_mode="layout").split("\n")
            if sum(map(len, lines)) > MAX_TEXT:
                raise IngestRefused("too large")
    except IngestRefused:
        raise
    except Exception:
        raise IngestRefused("corrupt") from None
    # shortcut: a PDF has no heading or table markup; two or more runs of 2+ spaces mark a table row, and no line is a heading. Upgrade with font-size rules.
    out: list[str] = []
    table: list[list[str]] = []

    def flush():
        nonlocal table
        out.extend(_rows(table) if len(table) > 1 else [" ".join(table[0])] if table else [])
        table = []

    for line in lines:
        cells = _CELLS.split(line.strip())
        if len(cells) > 1:
            table.append(cells)
            continue
        flush()
        out.append(line.strip())
    flush()
    return "\n".join(out)


def _read(path: Path) -> bytes:
    """The one read of the file: stat first, so an oversize file is never opened; the caller hashes and parses these same bytes."""
    if path.stat().st_size > MAX_BYTES:
        raise IngestRefused("too large")
    with open(path, "rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:   # grew after the stat
        raise IngestRefused("too large")
    return data


def parse(path: Path) -> str:
    """Normalised Markdown body (no front matter) for one file; raises IngestRefused."""
    path = Path(path)
    if path.suffix.lower() not in (".pdf", ".docx", ".md", ".txt"):
        raise IngestRefused("unsupported type")
    return _parse(path, _read(path))


def _parse(path: Path, data: bytes) -> str:
    kind = path.suffix.lower()
    if kind not in (".pdf", ".docx", ".md", ".txt"):
        raise IngestRefused("unsupported type")
    head = data[:8]   # the content decides the type; an encrypted .docx is an OLE file and is refused as such by _docx
    magic = {".pdf": head.startswith(b"%PDF-"), ".docx": head.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0"))}
    if magic.get(kind, not head.startswith((b"%PDF-", b"PK\x03\x04", b"\xd0\xcf\x11\xe0"))) is False:
        raise IngestRefused("corrupt")
    if kind == ".pdf":
        text = _pdf(data)
    elif kind == ".docx":
        text = _docx(data)
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise IngestRefused("corrupt") from None
    if "\x00" in text or len(text) > MAX_TEXT or not text.strip():
        raise IngestRefused("corrupt" if "\x00" in text or not text.strip() else "too large")
    text = _UNSAFE.sub("", text)
    if not text.strip():
        raise IngestRefused("corrupt")
    if not re.search(r"^# \S", text, re.M):   # the loader needs one title, first
        text = f"# {path.stem.replace('-', ' ')}\n\n{text}"
    return text


def ingest(src: Path, root: Path, *, audience: str, approved_by: str, effective_date: str, chain, tags: str = "") -> Path:
    """Write root/<stem>.md for the loader. Nothing is written unless the whole file parsed and passes the loader's own checks."""
    src, root = Path(src), Path(root)
    sha = None   # set once the bytes are read; an oversize file is never read, so its row has none
    ref = f"policy:{src.stem}" if re.fullmatch(r"[a-z][a-z0-9-]{0,40}", src.stem) else None

    def audit(decision: str, reason: str) -> None:
        chain.write(AuditEvent(kind="outcome", action="knowledge.ingest", decision=decision, rule_id="P-INGEST", reason=reason,
                               subject=SubjectRef(audience="knowledge"), sha=sha, ref=ref))

    dest, tmp = root / f"{src.stem}.md", root / f".{src.stem}.ingest"
    try:
        data = _read(src)   # ONE read: these bytes are hashed for the audit row and parsed, so a swap cannot split them
        sha = hashlib.sha256(data).hexdigest()
        try:
            passages.check_name(src)   # the loader's own rule, before anything is written
        except ValueError:
            raise IngestRefused("invalid name") from None
        if any(t not in passages.DOMAIN_TAGS for t in (tags.split(", ") if tags else [])):   # exactly "a, b" from the closed set: no newline can add a key
            raise IngestRefused("invalid document")
        if dest.exists():
            raise IngestRefused("already exists")
        body = _parse(src, data)
        tag_line = f"tags: {tags}\n" if tags else ""
        tmp.write_text(f"---\naudience: {audience}\napproved_by: {approved_by}\neffective_date: {effective_date}\n{tag_line}---\n{body}\n", encoding="utf-8")
        try:
            passages._parse(tmp)   # the loader's own checks: front matter values, one title
        except ValueError:
            raise IngestRefused("invalid document") from None
        try:
            os.replace(tmp, dest)
        except OSError:
            audit("error", "write failed")
            raise
        try:
            audit("ok", "ingested")   # only after the rename: an ok row never exists without its file
        except BaseException:
            dest.unlink(missing_ok=True)   # and no file without its row
            raise
    except IngestRefused as e:
        audit("error", e.reason)
        raise
    finally:
        tmp.unlink(missing_ok=True)
    return dest
