"""The negation rule is bounded to a sentence: a heading or bullet line is its own sentence, a quote cut off from a negation has its own code and
metric, and the check is linear (provider-modes 2a re-review N1-N4)."""
import re
import time
from pathlib import Path

from test_ground_evidence import answer, item, provider, search
from test_ground_evidence_rules import two
from test_otel_metrics import points
from test_otel_metrics import t as metrics_reader  # noqa: F401 (the fixture)

from synapse.knowledge.ground.evidence import ApprovedDoc, _check
from synapse.knowledge.ground.mapping import fold

DOCS = Path(__file__).resolve().parent.parent / "seed/sample-bank/knowledge/docs"
SENT = re.compile(r"(?<=[.!?])\s+")


def body(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("---\n", 2)[2]


def failures(doc: ApprovedDoc, quotes: list[str]) -> list[str]:
    return [q for q in quotes if _check(fold(q), doc)]


def test_text_under_a_negated_heading_is_a_sentence_of_its_own():
    d = ApprovedDoc.from_body("## Payments you did not authorise\n\nTell us at once. We refund you.\n\n- No annual fee\n- 0% on purchases\n", frozenset({"x"}))
    assert failures(d, ["Tell us at once.", "We refund you.", "0% on purchases", "Payments you did not authorise", "No annual fee"]) == []


def test_a_quote_cut_off_from_a_negation_in_its_own_line_still_fails():
    d = ApprovedDoc.from_body("We will not charge a fee for SWIFT payments.\n", frozenset({"x"}))
    from synapse.knowledge.ground.evidence import _check
    assert _check(fold("charge a fee for SWIFT payments."), d) == "negation_in_quote"
    assert _check(fold("We will not charge"), d) is None
    assert _check(fold("charge a fee for CHAPS"), d) == "text_mismatch"


def test_every_sentence_and_line_of_the_bank_corpus_is_a_quote_of_its_document():
    bad, n = [], 0
    for path in sorted(DOCS.glob("*.md")):
        if path.name == "README.md":
            continue
        raw = body(path)
        d = ApprovedDoc.from_body(raw, frozenset({"x"}))
        quotes = [line for line in raw.splitlines() if line.strip()] + [s for line in raw.splitlines() for s in SENT.split(line) if s.strip()]
        n += len(quotes)
        bad += [(path.name, q) for q in failures(d, quotes)]
    assert n > 500 and bad == []


def test_a_96k_document_where_every_occurrence_is_negated_is_checked_in_linear_time(clock_bound):
    d = ApprovedDoc.from_body("There is no fee. " * 5600 + "A fee applies.", frozenset({"x"}))
    start = time.perf_counter()
    for _ in range(5):
        failures(d, ["fee. There is no fee"])
    assert not clock_bound or (time.perf_counter() - start) / 5 < 0.2


def test_the_negation_reject_has_its_own_code_in_the_log_and_the_metric(caplog, metrics_reader):  # noqa: F811
    doc = ApprovedDoc.from_body("You will not be charged a fee for SWIFT payments.\n", frozenset({"fees"}))
    r = two(provider("a", answer(item("charged a fee for SWIFT payments.", doc="fees"))), provider("t", answer(item("You will not be charged", doc="fees", n=2))),
            verify="log", docs={"fees": doc})
    with caplog.at_level("WARNING"):
        search(r)
    assert "codes=negation_in_quote" in caplog.text and "text_mismatch" not in caplog.text
    [pt] = points(metrics_reader, "synapse.knowledge.evidence.rejected")
    assert pt.value == 1 and dict(pt.attributes) == {"synapse.knowledge.provider": "a", "synapse.knowledge.code": "negation_in_quote"}

