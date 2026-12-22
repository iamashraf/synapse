import json
import re
from pathlib import Path

from synapse.guard import screen
from synapse.knowledge.passages import document_paths
from scan_roots import SAMPLE_BANK_DOCS, scan

ROOT = Path(__file__).resolve().parent.parent / "knowledge"
DOCS = SAMPLE_BANK_DOCS
QUESTIONS = ROOT / "eval" / "questions.jsonl"
UNANSWERABLE = {"near_miss", "out_of_scope"}


def text(d: Path) -> str:
    return d.read_text(encoding="utf-8") if isinstance(d, Path) else (DOCS / f"{d}.md").read_text(encoding="utf-8")


def front_matter(d: Path) -> dict:
    lines = text(d).split("\n")
    assert lines[0] == "---", d
    end = lines.index("---", 1)
    return dict(line.split(": ", 1) for line in lines[1:end])


def audience(d: Path) -> str:
    return front_matter(d)["audience"]


def body(d: Path) -> str:
    return text(d).split("\n---\n", 1)[1]


def word_count(d: Path) -> int:
    return len(body(d).split())


def h2_count(d: Path) -> int:
    return sum(line.startswith("## ") for line in body(d).split("\n"))


def load() -> list[dict]:
    return [json.loads(line) for line in QUESTIONS.read_text(encoding="utf-8").splitlines() if line.strip()]


def answerable(qs: list[dict]) -> list[dict]:
    return [q for q in qs if q["kind"] not in UNANSWERABLE]


def unanswerable(qs: list[dict]) -> list[dict]:
    return [q for q in qs if q["kind"] in UNANSWERABLE]


def shingles(s: str, n: int) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", s.lower())
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def test_corpus_shape():
    docs = sorted(document_paths(DOCS))
    assert len(docs) == 34
    assert sum(audience(d) == "verified" for d in docs) == 2
    assert sum("superseded_by" in front_matter(d) for d in docs) == 2
    for d in docs:
        assert re.fullmatch(r"[a-z0-9-]+", d.stem)
        assert set(front_matter(d)) <= {"audience", "superseded_by", "approved_by", "effective_date", "tags"}
        assert audience(d) in {"public", "verified"}
        assert 190 <= word_count(d) <= 1200 and h2_count(d) >= 3, d.name
        assert body(d).count("\n# ") + body(d).startswith("# ") == 1, d.name


def test_readme_says_fictional():
    readme = (DOCS / "README.md").read_text(encoding="utf-8")
    assert "fictional" in readme and "coincidental" in readme and len(readme.strip().split("\n")) == 2


def test_superseded_documents_name_a_current_one():
    for d in document_paths(DOCS):
        target = front_matter(d).get("superseded_by")
        if target:
            assert (DOCS / f"{target}.md").exists() and "superseded" in body(d).split("\n", 1)[0].lower(), d.name


def test_fee_documents_have_tables():
    for d in scan(DOCS, "fees-*.md", 5, recursive=False):
        assert re.search(r"^\|.*\|\n\|[\s:|-]+\|$", body(d), re.M), d.name


def test_question_counts_and_splits():
    qs = load()
    assert len(qs) == 124 and len({q["id"] for q in qs}) == 124
    assert all(re.fullmatch(r"q\d{3}", q["id"]) and q["split"] in {"tuning", "heldout"} for q in qs)
    want = {"basic": 50, "constrained": 16, "conflicting": 10, "near_miss": 28, "out_of_scope": 20}
    for kind, n in want.items():
        assert sum(q["kind"] == kind for q in qs) == n
        assert sum(q["kind"] == kind and q["split"] == "heldout" for q in qs) == n // 2
    assert not {q["question"].lower() for q in qs if q["split"] == "tuning"} & {q["question"].lower() for q in qs if q["split"] == "heldout"}


def test_labels_point_at_real_text():
    for q in answerable(load()):
        assert q["docs"] and q["must_contain"]
        assert "near_doc" not in q, q["id"]
        assert any(all(s.lower() in text(d).lower() for s in q["must_contain"]) for d in q["docs"]), q["id"]
    for q in unanswerable(load()):
        assert q["docs"] == [] and q["must_contain"] == []
        assert q["kind"] != "near_miss" or (DOCS / f"{q['near_doc']}.md").exists()
        assert q["kind"] == "near_miss" or "near_doc" not in q, q["id"]


def test_conflicting_questions_name_the_current_document():
    for q in [q for q in load() if q["kind"] == "conflicting"]:
        assert any(front_matter(d).get("superseded_by") in q["docs"] for d in document_paths(DOCS)), q["id"]


def test_questions_are_paraphrases():
    for q in answerable(load()):
        assert not shingles(q["question"], 5) & set().union(*(shingles(text(d), 5) for d in q["docs"])), q["id"]


def test_corpus_passes_guard_screen():
    for d in document_paths(DOCS):
        assert not screen(text(d)).flagged, d.name


def test_fraud_reporting_numbers_are_the_24_hour_line():
    assert "| Lost or stolen cards and fraud | 020 7946 0199 | 24 hours, every day |" in text("guide-opening-hours-contact")
    for d in ("policy-fraud-scam-refunds", "policy-lost-stolen-cards"):
        assert "020 7946 0199" in text(d) and "020 7946 0100" not in text(d), d


def test_overdraft_example_matches_the_rate():
    doc = text("arranged-overdraft")
    ear, free, cost = (float(re.search(p, doc).group(1)) for p in
                       (r"([\d.]+)% EAR variable", r"\| Everyday Current Account \| £(\d+) \|", r"£500 used for 30 days .* about £([\d.]+)"))
    daily = (1 + ear / 100) ** (1 / 365) - 1
    assert round((500 - free) * daily * 30, 2) == cost


def test_no_table_cell_says_a_bare_none():
    # the model quotes a cell word for word, so "None" reaches the caller as "the fee is None"
    bare = [f"{d.name}: {line}" for d in document_paths(DOCS) for line in text(d).split("\n") if re.search(r"\|\s*None\s*(\||$)", line)]
    assert bare == []
