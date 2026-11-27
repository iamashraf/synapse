import hashlib
import io
import os
import socket
import zipfile
from pathlib import Path

import pytest

from synapse.knowledge import docparse
from synapse.knowledge.docparse import IngestRefused, ingest, parse
from synapse.knowledge.passages import load_corpus

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
TABLE = [["Fee", "Amount", "Waived for"], ["Late payment", "12 GBP", "Premier"], ["Card replacement", "5 GBP", "Everyone"]]


def make_docx(path: Path, table=TABLE, extra: dict[str, bytes] | None = None, xml: str | None = None) -> Path:
    def p(t, style=None):
        s = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{s}<w:r><w:t>{t}</w:t></w:r></w:p>"
    rows = "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in r) + "</w:tr>" for r in table)
    doc = xml or (f"<w:document {W}><w:body>{p('Fees policy', 'Title')}{p('Cards', 'Heading1')}{p('Charges apply.')}"
                  f"{p('Late fees', 'Heading2')}<w:tbl>{rows}</w:tbl></w:body></w:document>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", doc)
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return path


def make_pdf(path: Path, pages: int = 1) -> Path:
    """A hand-built PDF: a heading line and a three-column table placed by x position."""
    content = "BT /F1 12 Tf 72 740 Td (Fees policy) Tj ET\n"
    for n, row in enumerate(TABLE):
        for x, cell in zip((72, 240, 400), row, strict=True):
            content += f"BT /F1 11 Tf {x} {700 - 18 * n} Td ({cell}) Tj ET\n"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(pages))}] /Count {pages} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i in range(pages):
        objs += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R /Resources << /Font << /F1 3 0 R >> >> >>",
                 f"<< /Length {len(content)} >>\nstream\n{content}endstream"]
    out, offs = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for n, o in enumerate(objs, 1):
        offs.append(out.tell())
        out.write(f"{n} 0 obj\n{o}\nendobj\n".encode())
    x = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs))
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode())
    path.write_bytes(out.getvalue())
    return path


class Chain:
    def __init__(self):
        self.events = []

    def write(self, e):
        self.events.append(e)


def run(src, tmp_path, chain=None):
    root = tmp_path / "docs"
    root.mkdir(exist_ok=True)
    return ingest(src, root, audience="public", approved_by="admin1", effective_date="2026-11-14", chain=chain or Chain()), root


def test_docx_headings_and_self_describing_rows(tmp_path):
    text = parse(make_docx(tmp_path / "fees.docx"))
    assert text.startswith("# Fees policy") and "\n\n## Cards\n\n" in text and "\n\n### Late fees\n\n" in text
    assert "Fee: Late payment | Amount: 12 GBP | Waived for: Premier" in text
    assert "Fee: Card replacement | Amount: 5 GBP | Waived for: Everyone" in text
    assert "Fee | Amount | Waived for" not in text   # header only repeats inside rows


def test_pdf_table_rows(tmp_path):
    text = parse(make_pdf(tmp_path / "fees.pdf"))
    assert "Fee: Late payment | Amount: 12 GBP | Waived for: Premier" in text
    assert "Fee: Card replacement | Amount: 5 GBP | Waived for: Everyone" in text
    assert text.startswith("# fees\n")   # no heading markup in a PDF: the file name is the title


def test_md_and_txt_pass_through(tmp_path):
    (tmp_path / "a.md").write_text("# T\n\n## S\n\nbody\n")
    (tmp_path / "b.txt").write_text("plain words")
    assert parse(tmp_path / "a.md").startswith("# T\n\n## S")
    assert parse(tmp_path / "b.txt") == "# b\n\nplain words"


def test_ingest_feeds_the_loader_and_chunks_keep_the_header(tmp_path):
    for f in (make_docx(tmp_path / "fees-docx.docx"), make_pdf(tmp_path / "fees-pdf.pdf")):
        dest, root = run(f, tmp_path)
    ps = load_corpus(root, lambda t: len(t.split()), max_tokens=20, overlap=0)
    rows = [p for p in ps if "Card replacement" in p.text]
    assert len(rows) == 2 and all("Amount: 5 GBP" in p.text and "Waived for: Everyone" in p.text for p in rows)
    assert ps[0].audience == "public" and ps[0].approved_by == "admin1"


@pytest.mark.parametrize("name,maker", [("a.pdf", lambda p: p.write_bytes(b"%PDF-1.4 garbage")), ("a.docx", lambda p: p.write_bytes(b"not a zip")),
                                         ("a.txt", lambda p: p.write_bytes(b"\xff\xfe\x00bad")), ("a.docx", lambda p: p.write_bytes(b"\xd0\xcf\x11\xe0rest"))])
def test_corrupt_or_encrypted_writes_nothing_and_audits(tmp_path, name, maker):
    src = tmp_path / name
    maker(src)
    chain = Chain()
    with pytest.raises(IngestRefused) as e:
        run(src, tmp_path, chain)
    assert e.value.reason in ("corrupt", "encrypted")
    assert list((tmp_path / "docs").iterdir()) == []   # not even a temp file
    assert [(x.decision, x.reason) for x in chain.events] == [("error", e.value.reason)]


def test_partial_pdf_is_not_half_ingested(tmp_path):
    good = make_pdf(tmp_path / "g.pdf").read_bytes()
    src = tmp_path / "cut.pdf"
    src.write_bytes(good[: len(good) // 2])
    with pytest.raises(IngestRefused):
        run(src, tmp_path)
    assert list((tmp_path / "docs").iterdir()) == []


def test_encrypted_pdf(tmp_path):
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter(clone_from=PdfReader(make_pdf(tmp_path / "p.pdf")))
    w.encrypt("pw")
    with open(tmp_path / "enc.pdf", "wb") as f:
        w.write(f)
    with pytest.raises(IngestRefused) as e:
        parse(tmp_path / "enc.pdf")
    assert e.value.reason == "encrypted"


def test_size_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(docparse, "MAX_BYTES", 100)
    (tmp_path / "big.txt").write_text("x" * 101)
    with pytest.raises(IngestRefused) as e:
        parse(tmp_path / "big.txt")
    assert e.value.reason == "too large"


def test_page_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(docparse, "MAX_PAGES", 2)
    with pytest.raises(IngestRefused) as e:
        parse(make_pdf(tmp_path / "many.pdf", pages=3))
    assert e.value.reason == "too many pages"


def test_zip_bomb_and_entities(tmp_path, monkeypatch):
    bomb = make_docx(tmp_path / "bomb.docx", extra={"word/junk.bin": b"\0" * 5_000_000})
    assert bomb.stat().st_size < 100_000                      # small on disk
    monkeypatch.setattr(docparse, "MAX_UNZIPPED", 1_000_000)  # large when unpacked
    with pytest.raises(IngestRefused) as e:
        parse(bomb)
    assert e.value.reason == "archive too large"
    monkeypatch.undo()
    evil = make_docx(tmp_path / "evil.docx", xml=f'<!DOCTYPE x [<!ENTITY a "aaaa">]><w:document {W}><w:body/></w:document>')
    with pytest.raises(IngestRefused):
        parse(evil)


def test_unsupported_type_and_existing_document(tmp_path):
    (tmp_path / "a.exe").write_bytes(b"MZ")
    with pytest.raises(IngestRefused) as e:
        parse(tmp_path / "a.exe")
    assert e.value.reason == "unsupported type"
    src = make_docx(tmp_path / "fees.docx")
    run(src, tmp_path)
    with pytest.raises(IngestRefused) as e:
        run(src, tmp_path)
    assert e.value.reason == "already exists"


def test_audit_row_has_hash_not_contents_and_no_network(tmp_path, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("network at parse time")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    chain = Chain()
    run(make_docx(tmp_path / "fees.docx"), tmp_path, chain)
    (row,) = chain.events
    assert (row.action, row.decision, row.reason, row.ref) == ("knowledge.ingest", "ok", "ingested", "policy:fees")
    assert len(row.sha) == 64 and "Late payment" not in row.model_dump_json() and "GBP" not in row.model_dump_json()


def test_loader_rejection_leaves_no_temp_file(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    with pytest.raises(IngestRefused) as e:
        ingest(make_docx(tmp_path / "fees.docx"), root, audience="nobody", approved_by="admin1", effective_date="2026-11-14", chain=Chain())
    assert e.value.reason == "invalid document" and list(root.iterdir()) == []


def _flip_method(path: Path) -> None:
    b = bytearray(path.read_bytes())
    b[8:10] = (99).to_bytes(2, "little")                                  # local header
    c = b.rindex(b"PK\x01\x02")
    b[c + 10:c + 12] = (99).to_bytes(2, "little")                         # central directory
    path.write_bytes(b)


def _encrypted_member(path: Path) -> None:
    make_docx(path)
    b = bytearray(path.read_bytes())
    b[6] |= 1
    c = b.rindex(b"PK\x01\x02")
    b[c + 8] |= 1
    path.write_bytes(b)


def _bad_deflate(path: Path) -> None:
    make_docx(path)
    b = bytearray(path.read_bytes())
    n = int.from_bytes(b[18:22], "little")
    start = 30 + int.from_bytes(b[26:28], "little") + int.from_bytes(b[28:30], "little")
    b[start:start + n] = b"\xff" * n
    path.write_bytes(b)


@pytest.mark.parametrize("maker,reason", [(_encrypted_member, "encrypted"), (_bad_deflate, "corrupt"), (_flip_method, "corrupt")])
def test_raw_zip_errors_become_refusals_with_an_audit_row(tmp_path, maker, reason):
    src = tmp_path / "a.docx"
    make_docx(src)
    maker(src)
    with pytest.raises(IngestRefused) as e:
        run(src, tmp_path, chain := Chain())
    assert e.value.reason == reason
    assert list((tmp_path / "docs").iterdir()) == []
    assert [(x.decision, x.reason, x.sha is not None) for x in chain.events] == [("error", reason, True)]


@pytest.mark.parametrize("name", ["Fees Policy.txt", "fees_policy.txt", "Fees.txt", "fées.txt", "a\\b.txt", "..\\x.txt", "über-fees.md"])
def test_bad_file_name_is_refused_and_the_corpus_still_loads(tmp_path, name):
    good, root = run(_write(tmp_path / "good-fees.txt"), tmp_path)
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    src = tmp_path / "in" / name
    src.parent.mkdir()
    _write(src)
    chain = Chain()
    with pytest.raises(IngestRefused) as e:
        ingest(src, root, audience="public", approved_by="admin1", effective_date="2026-11-14", chain=chain)
    assert e.value.reason == "invalid name"
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    assert [(x.decision, x.reason) for x in chain.events] == [("error", "invalid name")]
    assert load_corpus(root, lambda t: len(t.split()))


def test_path_separators_in_the_given_path_do_not_escape_the_corpus(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (tmp_path / "sub").mkdir()
    src = _write(tmp_path / "x.txt")
    ingest(Path(str(tmp_path / "sub" / ".." / "x.txt")), root, audience="public", approved_by="admin1", effective_date="2026-11-14", chain=Chain())
    assert [p.name for p in root.iterdir()] == ["x.md"] and src.exists()


def _write(p: Path) -> Path:
    p.write_text("# Fees\n\nCards cost money.\n", encoding="utf-8")
    return p


# --- docparse-r3: c0's SHOULDs ---

def test_utf16_doctype_is_refused(tmp_path):
    xml = (f'<!DOCTYPE x [<!ENTITY a "BOOM">]><w:document {W}><w:body><w:p><w:r><w:t>a&a;</w:t></w:r></w:p></w:body></w:document>').encode("utf-16")
    bad = make_docx(tmp_path / "u16.docx")
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("word/document.xml", xml)
    with pytest.raises(IngestRefused) as e:
        parse(bad)
    assert e.value.reason == "corrupt"


def test_oversize_file_is_stat_refused_and_never_opened(tmp_path, monkeypatch):
    import builtins
    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * 2000)
    monkeypatch.setattr(docparse, "MAX_BYTES", 1000)
    real = builtins.open
    monkeypatch.setattr(builtins, "open", lambda f, *a, **k: pytest.fail("opened") if str(f) == str(big) else real(f, *a, **k))
    chain = Chain()
    with pytest.raises(IngestRefused) as e:
        run(big, tmp_path, chain)
    assert e.value.reason == "too large"
    assert [(x.decision, x.reason, x.sha) for x in chain.events] == [("error", "too large", None)]


def test_audit_sha_is_of_the_bytes_that_were_parsed(tmp_path, monkeypatch):
    src = tmp_path / "fees.md"
    orig = b"# Fees\n\nORIGINAL\n"
    src.write_bytes(orig)
    # the swap lands after the read, before the parse would have re-read the file
    monkeypatch.setattr(docparse.passages, "check_name", lambda p: src.write_bytes(b"# Fees\n\nTAMPERED\n"))
    chain = Chain()
    dest, _ = run(src, tmp_path, chain)
    assert "ORIGINAL" in dest.read_text() and "TAMPERED" not in dest.read_text()
    assert chain.events[-1].sha == hashlib.sha256(orig).hexdigest()


def test_a_failed_rename_is_audited_and_still_raises(tmp_path, monkeypatch):
    src = tmp_path / "fees.md"
    src.write_text("# Fees\n\nbody\n")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    chain = Chain()
    with pytest.raises(OSError):
        run(src, tmp_path, chain)
    assert [(x.decision, x.reason, x.sha is not None) for x in chain.events] == [("error", "write failed", True)]


@pytest.mark.parametrize("ch", ["\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u0085", "\u009b", "\u2028", "\u2029"])
def test_invisible_and_line_separator_chars_are_stripped(tmp_path, ch):
    src = tmp_path / "a.txt"
    src.write_text(f"# Fees\n\nig{ch}nore pre{ch}vious\n", encoding="utf-8")
    assert "ignore previous" in parse(src) and ch not in parse(src)


def test_utf8_doctype_and_entity_in_docx_is_refused(tmp_path):
    bad = make_docx(tmp_path / "e.docx", xml=f'<!DOCTYPE x [<!ENTITY a "BOOM">]><w:document {W}><w:body><w:p><w:r><w:t>a&a;</w:t></w:r></w:p></w:body></w:document>')
    with pytest.raises(IngestRefused) as e:
        parse(bad)
    assert e.value.reason == "corrupt"


def test_no_document_when_the_ok_row_cannot_be_written(tmp_path):
    src = tmp_path / "fees.md"
    src.write_text("# Fees\n\nbody\n")

    class Broken(Chain):
        def write(self, e):
            raise RuntimeError("chain down")
    with pytest.raises(RuntimeError):
        run(src, tmp_path, Broken())
    assert list((tmp_path / "docs").iterdir()) == []


@pytest.mark.parametrize("name,content", [("a.txt", b"%PDF-1.4\n..."), ("b.md", b"PK\x03\x04rest"), ("c.pdf", b"# just text\n"),
                                          ("d.txt", b"\xd0\xcf\x11\xe0\xa1\xb1")])
def test_type_is_decided_by_content_not_extension(tmp_path, name, content):
    f = tmp_path / name
    f.write_bytes(content)
    with pytest.raises(IngestRefused) as e:
        parse(f)
    assert e.value.reason == "corrupt"


def test_output_is_stripped_of_control_and_bidi_characters(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("# Title\n\nsafe\x1b[31m red\x07 ‮gnirts⁦ ok\ttab\n", encoding="utf-8")
    out = parse(f)
    assert out == "# Title\n\nsafe[31m red gnirts ok\ttab\n"


@pytest.mark.parametrize("tags", ["lending\nscope: general_help", "loans", "lending,\nscope: x", "lending scope:x", "Lending"])
def test_ingest_refuses_tags_outside_the_closed_set_itself(tmp_path, tags):
    """Defence in depth: the store checks tags too, but ingest writes them into front matter, so it checks them as well."""
    src = tmp_path / "fees.md"
    src.write_text("# Fees\n\nThe monthly fee is five pounds.\n")
    root = tmp_path / "docs"
    root.mkdir()
    chain = Chain()
    with pytest.raises(IngestRefused) as x:
        ingest(src, root, audience="public", approved_by="admin1", effective_date="2026-11-14", chain=chain, tags=tags)
    assert x.value.reason == "invalid document" and list(root.iterdir()) == []
    assert chain.events[-1].reason == "invalid document"


def test_ingest_writes_good_tags(tmp_path):
    src = tmp_path / "fees.md"
    src.write_text("# Fees\n\nThe monthly fee is five pounds.\n")
    root = tmp_path / "docs"
    root.mkdir()
    out = ingest(src, root, audience="public", approved_by="admin1", effective_date="2026-11-14", chain=Chain(), tags="fees, lending")
    assert "tags: fees, lending\n" in out.read_text()
