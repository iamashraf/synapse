"""The knowledge sentence check: a plug-in for the voice worker's output check (synapse/workers/output.py).

It judges only the model's sentences against the passages the caller's reply was shown. The model writes plain text:
code finds the passage that supports each sentence (synapse/knowledge/support.py), and the figure and id checks run
against that passage. A stray [n] the model still writes is removed and ignored. Passage text is never an instruction
here, and nothing in a passage can release a sentence.
"""
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from synapse.knowledge.answers import figures_supported, ids_registered, is_advice, numeric_claims
from synapse.knowledge.citations import MARKER, strip_markers
from synapse.knowledge.support import SupportMatcher, default_matcher

_FRAGMENT = re.compile(r"\[[\d,\s]*\]?")
# a question that states a fact as it asks ("Did you know the Premier account is free?", "..., right?") is a claim in question form
_LEADING = re.compile(r"^(?:did you know|do you know that|did you realise|did you realize|(?:were|are) you aware)\b"
                      r"|,\s*(?:right|correct|isn't it|aren't they|isn't that so|don't you think)\s*\?$", re.I)


@dataclass
class AnswerOutcome:
    status: Literal["cited", "replaced", "partial", "tool_step"]
    spoken: str
    cited: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    pairs: list[tuple[str, list[dict]]] = field(default_factory=list)  # each released sentence and the passages that support it


class KnowledgeCheck:
    def __init__(self, visible: Mapping[int, dict], *, refusal: str, partial: str, disclosure: str,
                 after_answer: str | None = None, matcher: SupportMatcher | None = None) -> None:
        self.visible = visible  # read at check time, never copied or changed: tools add passages during the reply
        self.refusal, self.partial, self.disclosure, self.after_answer = refusal, partial, disclosure, after_answer
        self.matcher = matcher or default_matcher()
        self._held: str | None = None  # the last sentence no passage supports: dropped if a tool call follows, judged at the next one
        self._waiting: list[str] = []  # questions seen before any answer text
        self._released: list[str] = []
        self._passages: list[dict] = []
        self._pairs: list[tuple[str, list[dict]]] = []
        self._failures: list[str] = []
        self._stray_marker = False  # the model wrote an [n]: stripped, never a reason to stop; the record keeps the signal
        self._ready: tuple[str, int, list[dict]] | None = None  # warm()'s match: (sentence, passages shown, matched)
        self._stopped = False
        self._tool_step = False
        self._finished = False
        self._spoken = ""

    def push(self, sentence: str) -> list[str]:
        out = self._judge_held()
        out += self._judge(sentence)
        self._spoken += "".join(out)
        return out

    def _judge_held(self) -> list[str]:
        held, self._held = self._held, None
        return self._judge(held, final=True) if held is not None else []

    def warm(self, sentence: str) -> None:
        """Match a sentence ahead of push(), so the caller can run the embedding in a worker thread."""
        text = _FRAGMENT.sub("", strip_markers(sentence)).strip()
        if text and self.visible and not self._stopped:
            self._ready = (text, len(self.visible), self.matcher.match(text, list(self.visible.values())))

    def _match(self, text: str) -> list[dict]:
        if not self.visible:
            return []
        if self._ready and self._ready[:2] == (text, len(self.visible)):
            return self._ready[2]
        return self.matcher.match(text, list(self.visible.values()))

    def _judge(self, sentence: str, final: bool = False) -> list[str]:
        if self._stopped:
            return []
        self._stray_marker = self._stray_marker or bool(MARKER.search(sentence))
        trailing = sentence[len(sentence.rstrip()):]
        text = _FRAGMENT.sub("", strip_markers(sentence)).strip()
        if not text:
            return []
        after_release = bool(self._released)
        if is_advice(text):
            return self._fail("advice", True)
        claims = numeric_claims(text)
        if text.endswith("?") and not claims and not _LEADING.search(text):  # a question that asserts something is judged like a statement
            if after_release:
                return [text + trailing]
            self._waiting.append(text + trailing)
            return []
        passages = [] if final else self._match(text)  # held: already tried, nothing new since
        if not passages and not (final or text.endswith("?")):
            self._held = sentence  # a tool call may follow ("let me check"): only the last sentence before it is forgiven, as before
            return []
        if not passages:
            # dropped, never spoken; only a figure stops the reply. An answer with no supported sentence still ends in the refusal (finish)
            return self._fail("uncited", bool(claims))
        if not figures_supported(text, [p["text"] for p in passages]):
            return self._fail("figures", True)
        if not ids_registered(text, passages):
            return self._fail("source", True)
        out = [*self._waiting, text + trailing]
        self._waiting = []
        self._released += out
        self._passages += passages
        self._pairs.append((text, passages))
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
        out = self._judge_held()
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
                             [*self._failures, *("stray_marker",) * self._stray_marker], list(self._pairs))
