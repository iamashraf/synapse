"""Markdown bank documents: front matter, title and heading-labelled sections, and the Passage the provider layer maps evidence to."""
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from synapse.knowledge.idtokens import canon, id_tokens, within

AUDIENCES = {"public", "verified"}
KEYS = {"audience", "superseded_by", "approved_by", "effective_date", "tags", "scope"}
# the built-in closed set of domain tags a document or a question may carry; domain_pack.tags() is the active set, and an unknown tag in front matter is refused
DOMAIN_TAGS = frozenset({"fees", "cards", "accounts", "lending", "mortgages", "savings", "payments", "international", "service", "offers"})
SHARED = "shared"   # a document with no scope line is visible to every scope
SCOPE = re.compile(r"[a-z][a-z0-9_]{0,39}")   # an agent label
APPROVER = re.compile(r"[a-z][a-z0-9_.-]{1,40}")
_HEADING = re.compile(r"(#{1,6})\s+(.*\S)\s*$")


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
    valid_until: str | None = None   # exclusive end of an old edition's validity (contract v0.4 E13), None when current or end unknown
    sized: bool = False   # the provider sized this text to the evidence budget Synapse sent (contract v0.5): it is never trimmed again
    evidence_truncated: bool = False   # sized: shorter than the provider's section that holds the quote
    exceeds_budget: bool = False   # sized: the quote alone is over the budget, so the text is the quote's own units


def parse(path: Path) -> tuple[dict[str, str], str, list[tuple[list[str], list[str]]]]:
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
    if not APPROVER.fullmatch(meta.get("approved_by", "")):   # an unapproved document must not reach the approved source
        raise ValueError(f"{path.name}: approved_by is required and must match {APPROVER.pattern}")
    try:
        date.fromisoformat(meta.get("effective_date", ""))
    except ValueError:
        raise ValueError(f"{path.name}: effective_date is required, as YYYY-MM-DD") from None
    from synapse.knowledge.domain_pack import tags   # domain_pack reads DOMAIN_TAGS from here
    allowed = tags()
    bad = [t for t in meta.get("tags", "").replace(",", " ").split() if t not in allowed]
    if bad:
        raise ValueError(f"{path.name}: unknown tag {bad}; allowed: {sorted(allowed)}")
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
            if bad := [t for t in id_tokens(h) if not within(canon(t), stem)]:
                raise ValueError(f"{path.name}: heading {h!r} holds an identifier {bad[0]!r} that is not in the file name")
    return meta, title, sections


def document_paths(root: Path) -> list[Path]:
    """Every *.md in root except README.md, which describes the folder and is not a document."""
    return sorted(p for p in Path(root).glob("*.md") if p.name != "README.md")


def check_name(path: Path) -> None:
    """The document file-name rule; docparse.ingest calls it before writing so a refused name never reaches the drafts."""
    if not re.fullmatch(r"[a-z0-9-]+", path.stem):
        raise ValueError(f"{path.name}: file name must match [a-z0-9-]+")
