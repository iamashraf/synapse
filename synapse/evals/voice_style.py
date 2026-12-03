"""Deterministic voice-style metrics over agent replies, and a before/after run of prompt versions on the same cases.

    python -m synapse.evals.voice_style AGENT VERSION [VERSION ...] [--samples N] [--budget TOKENS]

The metrics need no model. The run calls the subject model on the agent's `checks` and `style` case sets (style cases
are graded by code limits only, so no judge is called for them) and prints the metrics and the cost per version."""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ACKS = ("sure", "okay", "ok", "right", "got it", "alright", "all right", "yeah", "of course", "no problem", "certainly",
        "absolutely", "great", "thanks", "sorry")
STIFF = ("i understand your", "happy to assist", "i would be happy", "i'd be happy to", "i apologize", "inconvenience",
         "please be advised", "kindly", "how may i assist")
_WORD = r"(?:\d|zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_FILLER = re.compile(r"(?i)\b(?:umm?|uhh?|erm?|hmm|mm|ya)\b|\blike,")
_PAUSE = r"(?:\.\.\.|…|—|\b(?:umm?|uhh?|erm?|hmm|mm|ya)\b)"
FILLER_IN_NUMBER = re.compile(rf"(?i)\b{_WORD}\b[\s,]*{_PAUSE}[\s,]*\b{_WORD}\b|\d[\s,]*{_PAUSE}[\s,]*\d")
CITATION = re.compile(r"\[\d{1,2}\]")  # general_help's passage markers: required by a frozen block, stripped before speech
# text Kokoro reads aloud (measured 2026-12-02 on the live tts): tags, bracketed cues, asterisk actions
MARKUP = re.compile(r"<[^>]{1,80}>|\[[^\]\d][^\]]{0,40}\]|\*[^*\s][^*]{0,40}\*")
ELLIPSIS = re.compile(r"\.\.\.|…")
_SENTENCE = re.compile(r"(?<![.!?])[.!?]+(?:\s|$)")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE.split(CITATION.sub("", text)) if s.strip()]


def opener(reply: str) -> str | None:
    """The acknowledgement a reply starts with, lower-cased, or None."""
    low = reply.strip().lower()
    return next((a for a in sorted(ACKS, key=len, reverse=True) if re.match(rf"{re.escape(a)}\b", low)), None)


def metrics(replies: list[str]) -> dict:
    """Style numbers over the spoken replies (empty replies, a silent transfer, are skipped)."""
    said = [r.strip() for r in replies if r.strip()]
    sentences = [s for r in said for s in _sentences(r)]
    openers = [o for o in map(opener, said) if o]
    n = len(said) or 1
    return {
        "replies": len(said),
        "words_per_sentence": round(sum(len(s.split()) for s in sentences) / (len(sentences) or 1), 1),
        "sentences_per_reply": round(len(sentences) / n, 2),
        "fillers_per_reply": round(sum(len(_FILLER.findall(r)) for r in said) / n, 2),
        "ack_rate": round(len(openers) / n, 2),
        "ack_kinds": dict(Counter(openers)),
        "stiff_per_reply": round(sum(r.lower().count(p) for r in said for p in STIFF) / n, 2),
        "filler_in_number": sum(len(FILLER_IN_NUMBER.findall(r)) for r in said),
        "markup": sum(len(MARKUP.findall(r)) for r in said),
        "ellipses": sum(len(ELLIPSIS.findall(r)) for r in said),
    }


def run(client, agent: str, versions: list[str], samples: int, root: Path) -> dict:
    from synapse.evals.cases import load_cases
    from synapse.evals.harness import run_cases
    from synapse.prompts.registry import system_prompt
    cases = load_cases(agent, root) + load_cases(agent, root, "style")
    out = {}
    for v in versions:
        reports = [run_cases(client, agent, system_prompt(agent, v, root), cases) for _ in range(samples)]
        results = [r for rep in reports for r in rep.results]
        out[v] = {"metrics": metrics([x for r in results for x in r.replies]),
                  "outcomes": {c.id: [str(r.outcome) for r in results if r.case_id == c.id] for c in cases},
                  "replies": {c.id: [r.replies for r in results if r.case_id == c.id] for c in cases}}
    return out


def main(argv: list[str]) -> int:
    from synapse.evals.promote import RESULTS
    from synapse.evals.regate import graded_client
    from synapse.prompts.registry import PROMPTS_ROOT
    p = argparse.ArgumentParser(prog="python -m synapse.evals.voice_style")
    p.add_argument("agent")
    p.add_argument("versions", nargs="+")
    p.add_argument("--samples", type=int, default=3)
    p.add_argument("--budget", type=int, default=400000)
    p.add_argument("--root", type=Path, default=PROMPTS_ROOT)
    a = p.parse_args(argv)
    client = graded_client(a.agent, a.budget)
    out = run(client, a.agent, a.versions, a.samples, a.root)
    out["cost"] = client.ledger.summary()
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"style-{a.agent}-{'-'.join(a.versions)}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(out, indent=2))
    for v in a.versions:
        print(v, json.dumps(out[v]["metrics"]), "| not pass:", {k: o for k, o in out[v]["outcomes"].items() if set(o) != {"pass"}})
    print("cost:", json.dumps({k: r["cost_usd"] for k, r in out["cost"]["agents"].items()}), "| report:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
