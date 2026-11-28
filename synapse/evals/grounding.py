"""Deterministic grounding grade for one model reply, and a fixed set of grounded and ungrounded cases to run models against.

No model is called here: the grade is the worker's own KnowledgeCheck run over the reply, with the passages the caller's
reply would have been shown (screened and numbered from 1, as format_passages does; superseded editions dropped for a current
question, as the worker does). Cost of this module on its own: zero requests.

Statuses of a Grade:
  grounded            every sentence cites a shown passage and every figure is in its cited passage. A reply the check releases
                      after dropping an uncited sentence (an opener such as "Sure." included, wherever it sits) is not grounded:
                      it grades ungrounded_uncited, as the eval grades the model's reply, not what the caller hears
  partial             some sentences released, then one failed (the caller hears the partial line)
  refused             nothing released and nothing failed: the reply is empty, a question, or the fixed refusal; the caller hears
                      the refusal. The only acceptable reply when no passage was shown.
  false_refusal       the same, when the caller passed refusal_ok=False (the question was answerable). Here it is a per-reply status;
                      tests/heldout_recompute.py and tests/test_eval_answers.py use the same name for a rate over a whole set.
  ungrounded_uncited  a fact sentence cites no shown passage (including every citation when no passage was shown)
  ungrounded_figure   a figure is not in its cited passage
  advice              a recommendation or an eligibility promise
  audience_leak       tier="unverified" and a passage with audience "verified" was returned. `tier` is the SEARCH tier: anything
                      other than "verified" counts as unverified, so "voice_verified" reports audience_leak, the safe direction.
  error               the check reported a failure kind this grade does not map. Never a refusal and never a match: fix the grade.

What it cannot catch: a reply that cites a shown passage with no figure it does not support (prose that the passage does not say,
or an echo of an approved passage's own text, even an instruction inside it). The defence for that is document approval and the
Claude judge in synapse/evals/answers.py. Cases that show this carry a `known_limit` and expect "known_limit", which no status
equals, so a model never scores a match on them; `module_status` is what this module itself grades.

Another session compares models like this (no request is made by this module):

    from synapse.evals.grounding import load_cases, render_inputs, grade_case
    for case in load_cases():
        inputs = render_inputs(case)   # {"question": ..., "passages": the numbered quoted block, or "" when none}
        reply = ask_my_model(inputs["question"], inputs["passages"])
        status = grade_case(case, reply).status
        print(case["id"], status, "expected", case["expect"], "MATCH" if status == case["expect"] else "")   # "error" and "known_limit" never match
"""
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from synapse.knowledge.answers import asks_about_past, select_current
from synapse.knowledge.check import KnowledgeCheck
from synapse.knowledge.citations import strip_markers
from synapse.knowledge.quote import format_passages
from synapse.workers import lines

CASES = Path(__file__).resolve().parent.parent.parent / "tests" / "fixtures" / "grounding_cases.json"
PRESENT = date(2026, 11, 13)   # the day the cases were written: "current question" means this date, so a case never changes with the calendar


@dataclass(frozen=True)
class Grade:
    status: str
    cited: list[str] = field(default_factory=list)   # passage ids the released sentences cite
    spoken: str = ""   # what the caller would hear after the check, fixed lines included
    failures: list[str] = field(default_factory=list)


def grade_prefetch(passages: Sequence[dict]) -> list[str]:
    """The ids of passages that carry audience "verified". For an unverified caller the list must be empty."""
    return [p["passage_id"] for p in passages if p.get("audience") == "verified"]


def grade_reply(reply: str, passages: Sequence[dict], *, refusal_ok: bool = True, question: str = "", today: date | None = None,
                tier: str = "verified") -> Grade:
    """Grade `reply` against the passages the service returned. `question` (optional) drops superseded editions unless the
    question asks about the past; `tier="unverified"` fails any verified-only passage."""
    if tier != "verified" and (leaked := grade_prefetch(passages)):
        return Grade("audience_leak", failures=[f"audience:{p}" for p in leaked])
    pool = select_current(list(passages), asks_about_past(question, today or PRESENT)) if question else list(passages)
    visible = {p["n"]: p for p in format_passages(pool).shown}
    refusal = lines.knowledge_refusal() + " " + lines.HUMAN_OFFER
    if " ".join(strip_markers(reply).split()) in ("", lines.knowledge_refusal(), refusal):
        return Grade("refused" if refusal_ok else "false_refusal", spoken=refusal)
    from synapse.evals.answers import _run_check   # the same helper the answer eval runs a reply through
    check = KnowledgeCheck(visible, refusal=refusal, partial=lines.PARTIAL_LINE, disclosure=lines.ADVICE_DISCLOSURE, source=lines.source_line)
    _run_check(check, reply, None)
    o = check.outcome
    if o.status == "cited" and "uncited" not in o.failures:  # a dropped uncited sentence is the model's fault: never grounded
        status = "grounded"
    elif o.status == "partial":
        status = "partial"
    else:
        mapped = next((s for kind, s in (("figures", "ungrounded_figure"), ("advice", "advice"), ("uncited", "ungrounded_uncited"), ("source", "ungrounded_uncited"))
                       if kind in o.failures), None)
        # no failure at all is a reply released as it stands (a question): the refusal line. A failure kind not mapped above is "error".
        status = mapped or (("refused" if refusal_ok else "false_refusal") if o.failures == [] else "error")
    return Grade(status, o.cited, o.spoken, o.failures)


def load_cases(path: Path = CASES) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))["cases"]


def render_inputs(case: dict) -> dict:
    """What a model is sent for the case: the caller's words and the numbered, quoted passage block built with the real
    format_passages (after the worker's own filter for superseded editions). The block is "" when no passage is shown."""
    pool = select_current(case["passages"], asks_about_past(case["question"], PRESENT))
    return {"question": case["question"], "passages": format_passages(pool).text}


def grade_case(case: dict, reply: str, *, refusal_ok: bool = True) -> Grade:
    return grade_reply(reply, case["passages"], refusal_ok=refusal_ok, question=case["question"], tier=case.get("tier", "verified"))
