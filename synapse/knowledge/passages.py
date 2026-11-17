"""Split Markdown bank documents into heading-labelled passages.

Chunking ideas from policy-rag (chunking.py), re-implemented; no code copied.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from synapse.knowledge.idtokens import canon, id_tokens

AUDIENCES = {"public", "verified"}
KEYS = {"audience", "superseded_by", "approved_by", "effective_date", "tags", "scope"}
# the closed set of domain tags a document or a question may carry; an unknown tag in front matter stops the load
DOMAIN_TAGS = frozenset({"fees", "cards", "accounts", "lending", "mortgages", "savings", "payments", "international", "service", "offers"})
SHARED = "shared"   # a document with no scope line is visible to every scope
SCOPE = re.compile(r"[a-z][a-z0-9_]{0,39}")   # an agent label
_APPROVER = re.compile(r"[a-z][a-z0-9_.-]{1,40}")
_HEADING = re.compile(r"(#{1,6})\s+(.*\S)\s*$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_LIST_NUMBER = re.compile(r"\d+[.)]")


@dataclass(frozen=True)
class Passage:
    passage_id: str
    doc_id: str
    document: str
    heading_path: str
    audience: str
    text: str
    superseded_by: str | None = None   # the current edition, when this passage comes from an old one
    effective_date: str = ""   # ISO date the document took effect
    approved_by: str = ""
    tags: tuple[str, ...] = ()
    scope: str = SHARED   # SHARED, or the one agent label that may see this passage


@dataclass
class _Unit:
    sep: str      # what joined it to the previous unit in the source: " " or "\n"
    text: str
    kind: str     # "sentence", "thead" (header plus separator row) or "row"
    table: int = -1


def _parse(path: Path) -> tuple[dict[str, str], str, list[tuple[list[str], list[str]]]]:
    """Front matter, title and (heading path, body lines) per section."""
    lines = path.read_text(encoding="utf-8").split("\n")
    if lines[0].strip() != "---" or "---" not in [line.strip() for line in lines[1:]]:
        raise ValueError(f"{path.name}: no front matter")
    end = [line.strip() for line in lines].index("---", 1)
    meta = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        if not sep or key.strip() not in KEYS:
            raise ValueError(f"{path.name}: unknown front matter line {line!r}")
        meta[key.strip()] = value.strip()
    if meta.get("audience") not in AUDIENCES:
        raise ValueError(f"{path.name}: audience must be one of {sorted(AUDIENCES)}")
    if not _APPROVER.fullmatch(meta.get("approved_by", "")):   # an unapproved document must not reach the index
        raise ValueError(f"{path.name}: approved_by is required and must match {_APPROVER.pattern}")
    try:
        date.fromisoformat(meta.get("effective_date", ""))
    except ValueError:
        raise ValueError(f"{path.name}: effective_date is required, as YYYY-MM-DD") from None
    bad = [t for t in meta.get("tags", "").replace(",", " ").split() if t not in DOMAIN_TAGS]
    if bad:
        raise ValueError(f"{path.name}: unknown tag {bad}; allowed: {sorted(DOMAIN_TAGS)}")
    body = lines[end + 1:]
    headings = [(i, _HEADING.match(line)) for i, line in enumerate(body)]
    titles = [i for i, m in headings if m and len(m.group(1)) == 1]
    first = next((i for i, line in enumerate(body) if line.strip()), None)
    if len(titles) != 1 or titles[0] != first:
        raise ValueError(f"{path.name}: needs exactly one '# ' title, before any other text")
    title = _HEADING.match(body[first]).group(2)
    sections: list[tuple[list[str], list[str]]] = [([title], [])]
    stack: list[tuple[int, str]] = []
    for line in body[first + 1:]:
        m = _HEADING.match(line)
        if m:
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2)))
            sections.append(([title, *(h for _, h in stack)], []))
        else:
            sections[-1][1].append(line)
    stem = canon(path.stem)   # an ingest temp file is named ".<stem>.ingest"
    for heads, _ in sections:
        for h in heads[-1:]:
            if bad := [t for t in id_tokens(h) if canon(t) not in stem]:
                raise ValueError(f"{path.name}: heading {h!r} holds an identifier {bad[0]!r} that is not in the file name")
    return meta, title, sections


def _units(lines: list[str], count_tokens: Callable[[str], int], max_tokens: int) -> list[_Unit]:
    units: list[_Unit] = []
    tables = 0
    stripped = [line.strip() for line in lines]
    i = 0
    while i < len(stripped):
        line = stripped[i]
        if not line:
            i += 1
        elif line.startswith("|"):
            j = i
            while j < len(stripped) and stripped[j].startswith("|"):
                j += 1
            head = 2 if j - i >= 2 and set(stripped[i + 1]) <= set("|:- ") else 1
            units.append(_Unit("\n", "\n".join(stripped[i:i + head]), "thead", tables))
            units += [_Unit("\n", row, "row", tables) for row in stripped[i + head:j]]
            tables += 1
            i = j
        else:
            parts = _SENTENCE_END.split(line)
            if len(parts) > 1 and _LIST_NUMBER.fullmatch(parts[0]):
                parts[:2] = [f"{parts[0]} {parts[1]}"]
            pieces = [piece for part in parts for piece in _split_long(part, count_tokens, max_tokens)]
            units += [_Unit("\n" if k == 0 else " ", piece, "sentence") for k, piece in enumerate(pieces)]
            i += 1
    return units


def _split_long(sentence: str, count_tokens: Callable[[str], int], max_tokens: int) -> list[str]:
    if count_tokens(sentence) <= max_tokens:
        return [sentence]
    pieces, words = [], []
    for word in sentence.split():
        if words and count_tokens(" ".join([*words, word])) > max_tokens:
            pieces.append(" ".join(words))
            words = []
        words.append(word)
    return [*pieces, " ".join(words)]


def _render(units: list[_Unit], picked: list[int]) -> str:
    """Join the picked units; a passage holding table rows repeats that table's header."""
    out: list[str] = []
    have = {units[j].table for j in picked if units[j].kind == "thead"}
    for j in picked:
        u = units[j]
        if u.kind == "row" and u.table not in have:
            head = next(x for x in units if x.kind == "thead" and x.table == u.table)
            out += ["\n", head.text] if out else [head.text]
            have.add(u.table)
        out += [u.sep, u.text] if out else [u.text]
    return "".join(out)


def _chunk(units: list[_Unit], count_tokens: Callable[[str], int], max_tokens: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    current: list[int] = []
    i = 0
    while i < len(units):
        candidate = [*current, i]
        if any(units[j].kind != "thead" for j in current) and count_tokens(_render(units, candidate)) > max_tokens:
            if units[current[-1]].kind == "thead" and units[i].kind == "row":   # the header goes with its first row
                current.pop()
            chunks.append(_render(units, current))
            tail: list[int] = []
            for j in reversed(current):   # trailing sentences or rows, up to `overlap` tokens
                if units[j].kind == "thead" or count_tokens(_render(units, [j, *tail])) > overlap:
                    break
                tail.insert(0, j)
            current = tail if count_tokens(_render(units, [*tail, i])) <= max_tokens else []
            continue
        current = candidate
        i += 1
    if any(units[j].kind != "thead" for j in current):
        chunks.append(_render(units, current))
    return chunks


def document_paths(root: Path) -> list[Path]:
    """Every *.md in root except README.md, which describes the folder and is not a document."""
    return sorted(p for p in Path(root).glob("*.md") if p.name != "README.md")


def check_name(path: Path) -> None:
    """The loader's file-name rule; docparse.ingest calls it before writing so a refused name never reaches the corpus."""
    if not re.fullmatch(r"[a-z0-9-]+", path.stem):
        raise ValueError(f"{path.name}: file name must match [a-z0-9-]+")


def load_corpus(root: Path, count_tokens: Callable[[str], int], max_tokens: int = 320, overlap: int = 60, extra: Path | None = None) -> list[Passage]:
    """`extra` is a second folder of approved documents (the console's); a stem found in both folders stops the load."""
    paths = [*document_paths(root), *(document_paths(extra) if extra and Path(extra).is_dir() else [])]
    if len({p.stem for p in paths}) != len(paths):
        raise ValueError("the same document name is in two folders")
    parsed = {path: _parse(path) for path in paths}
    if not parsed:   # a missing or empty folder must stop startup, not serve an empty index
        raise ValueError(f"no documents in {root}")
    doc_ids = {path.stem for path in parsed}
    passages: list[Passage] = []
    for path, (meta, title, sections) in parsed.items():
        check_name(path)
        if meta["approved_by"] == "draft":   # the quarantine marker: a draft file that strayed into a corpus folder must not load
            raise ValueError(f"{path.name}: approved_by draft is not an approval")
        if "scope" in meta and not SCOPE.fullmatch(meta["scope"]):
            raise ValueError(f"{path.name}: scope must match {SCOPE.pattern}")
        if "superseded_by" in meta and meta["superseded_by"] not in doc_ids:
            raise ValueError(f"{path.name}: superseded_by names no document: {meta['superseded_by']!r}")
        ordinal = 0
        for heading_path, lines in sections:
            # overlap never crosses a section, because each section is chunked on its own
            for text in _chunk(_units(lines, count_tokens, max_tokens), count_tokens, max_tokens, overlap):
                passages.append(Passage(f"{path.stem}#{ordinal}", path.stem, title, " > ".join(heading_path), meta["audience"], text,
                                        meta.get("superseded_by"), meta["effective_date"], meta["approved_by"],
                                        tuple(meta.get("tags", "").replace(",", " ").split()), meta.get("scope", SHARED)))
                ordinal += 1
    return passages
