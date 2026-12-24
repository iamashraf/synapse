"""The knowledge sentence check: a plug-in for the voice worker's output check (synapse/workers/output.py).

It judges only the model's sentences against the passages the caller's reply was shown. Passage text is never an
instruction here: a [n] inside passage text is not a citation, and nothing in a passage can release a sentence.
"""
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from synapse.knowledge.answers import figures_supported, ids_registered, is_advice, numeric_claims
from synapse.knowledge.citations import MARKER, strip_markers

_PARTIAL_TAIL = re.compile(r"\[[\d,\s]{0,12}$")
_LEADING_MARKERS = re.compile(rf"\s*(?:{MARKER.pattern}\s*)+")
_FRAGMENT = re.compile(r"\[[\d,\s]*\]?")
# the model's own "no information" sentence (the cite_passages rule tells it to say so with no marker) and the code line's words
_DECLINE = re.compile(r"(?:sorry,?\s+)?i\s+(?:do not|don't|dont)\s+have\s+(?:that|this)(?:\s+information|\s+in our documents)?\.?", re.I)


@dataclass
class AnswerOutcome:
    status: Literal["cited", "replaced", "partial", "tool_step"]
    spoken: str
    cited: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    dropped: int = 0  # unmarked sentences dropped without stopping the reply (counts only, never their text)
    dropped_figure: int = 0  # of those, the ones that carried a figure


class KnowledgeCheck:
    def __init__(self, visible: Mapping[int, dict], *, refusal: str, partial: str, disclosure: str,
                 after_answer: str | None = None) -> None:
        self.visible = visible  # read at check time, never copied or changed: tools add passages during the reply
        self.refusal, self.partial, self.disclosure, self.after_answer = refusal, partial, disclosure, after_answer
        self._held: str | None = None  # a sentence with no valid marker yet: one may follow the full stop
        self._waiting: list[str] = []  # questions seen before any answer text
        self._released: list[str] = []
        self._passages: list[dict] = []
        self._failures: list[str] = []
        self._drops: list[bool] = []  # one per silently dropped unmarked sentence: True when it carried a figure
        self._stopped = False
        self._tool_step = False
        self._finished = False
        self._spoken = ""
        self._head = ""

    def _valid(self, text: str) -> list[int]:
        return [n for m in MARKER.finditer(text) for n in map(int, m.group(1).split(",")) if n in self.visible]

    def push_clause(self, head: str) -> list[str]:
        self._head = head  # a citation and its figures are judged on the whole sentence
        return []

    def push(self, sentence: str) -> list[str]:
        sentence, self._head = self._head + sentence, ""
        out = self._push(sentence)
        self._spoken += "".join(out)
        return out

    def _push(self, sentence: str) -> list[str]:
        if self._stopped:
            return []
        out: list[str] = []
        if self._held is not None:
            held, self._held = self._held, None
            if _PARTIAL_TAIL.search(held):
                sentence = held + sentence  # a marker cut in two: join it before judging anything
            elif m := _LEADING_MARKERS.match(sentence):
                out += self._judge(held.rstrip() + m.group(0).rstrip() + held[len(held.rstrip()):])
                sentence = sentence[m.end():]
            else:
                out += self._judge(held)
        if not sentence.strip() or self._stopped:
            return out
        if _PARTIAL_TAIL.search(sentence) or not (self._valid(sentence) or sentence.rstrip().endswith("?")):
            self._held = sentence
            return out
        return out + self._judge(sentence)

    def _judge(self, sentence: str) -> list[str]:
        if self._stopped:
            return []
        trailing = sentence[len(sentence.rstrip()):]
        passages = [self.visible[n] for n in dict.fromkeys(self._valid(sentence))]
        text = _FRAGMENT.sub("", strip_markers(sentence)).strip()
        if not text:
            return []
        after_release = bool(self._released)
        if is_advice(text):
            return self._fail("advice", True)
        claims = numeric_claims(text)
        if text.endswith("?") and not claims:
            if after_release:
                return [text + trailing]
            self._waiting.append(text + trailing)
            return []
        if not passages:
            # dropped, never spoken; only a figure stops the reply. An answer with no cited sentence still ends in the refusal (finish)
            if _DECLINE.fullmatch(" ".join(text.split())):
                return self._fail("declined", False)  # the model's own refusal: not an uncited fact, nothing spoken changes
            self._drops.append(bool(claims))
            return self._fail("uncited", bool(claims))
        if not figures_supported(text, [p["text"] for p in passages]):
            return self._fail("figures", True)
        if not ids_registered(text, passages):
            return self._fail("source", True)
        out = [*self._waiting, text + trailing]
        self._waiting = []
        self._released += out
        self._passages += passages
        return out

    def _fail(self, kind: str, stops: bool) -> list[str]:
        self._failures.append(kind)
        if stops:
            self._stopped = True
            self._waiting = []
        return []

    def tool_call(self) -> list[str]:
        self._held, self._waiting, self._tool_step = None, [], True
        return []

    def finish(self) -> list[str]:
        out = self._finish()
        self._spoken += "".join(out)
        return out

    def _finish(self) -> list[str]:
        if self._finished:
            return []
        self._finished = True
        out: list[str] = []
        if self._held is not None:
            held, self._held = self._held, None
            out += self._judge(held)
        if not self._released:
            if self._tool_step and not self._failures:
                return out
            line = self.disclosure if "advice" in self._failures else self.refusal
            return [*out, line] if line else out  # an empty refusal: the caller says its own line after the reply
        tail = []  # no citation is said or written to the caller: staff read it from the line's grounding and the answer record
        if self._stopped:
            tail.append(self.disclosure if "advice" in self._failures else self.partial)
        if self.after_answer:
            tail.append(self.after_answer)
        if not tail:
            return out
        spoken = self._spoken + "".join(out)
        lead = "" if spoken[-1:].isspace() else " "
        return [*out, lead + " ".join(tail)]

    @staticmethod
    def _unique(passages: list[dict]) -> list[dict]:
        return list({p["passage_id"]: p for p in passages}.values())

    @property
    def tool_called(self) -> bool:
        """The model called a tool in this reply, whatever it said first."""
        return self._tool_step

    @property
    def released(self) -> list[str]:
        """The model's own sentences that were released, without the fixed lines code adds (the evals judge these)."""
        return list(self._released)

    @property
    def outcome(self) -> AnswerOutcome:
        cited = self._unique(self._passages)
        if not self._released:
            status = "tool_step" if self._tool_step and not self._failures else "replaced"
        else:
            status = "partial" if self._stopped else "cited"
        return AnswerOutcome(status, self._spoken, [p["passage_id"] for p in cited], list(dict.fromkeys(p["document"] for p in cited)),
                             list(self._failures), len(self._drops), sum(self._drops))
