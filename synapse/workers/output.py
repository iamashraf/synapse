"""The output check: the model's reply is held to a sentence end, each sentence passes an ordered list of checks, and only
then is it released to speech. Fixed lines said by code never come through here."""
import logging
import re
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable
from typing import Protocol

from livekit.agents import FlushSentinel, llm
from synapse.guard import mask_keeping_numbers, mask_speech
from synapse.guard.patterns import is_digit_word
from synapse.guard.vocab import Vocab
from synapse.knowledge.answers import has_number, product_claim
from synapse.workers import lines
from synapse.workers.fixed_audio import clause_cut

log = logging.getLogger(__name__)
MAX_HOLD_CHARS = 400  # past this many held characters with no sentence end, release at a safe space
_BOUNDARY = re.compile(r"[.!?]+\s+|\n\s*")
_SPACE = re.compile(r"\s+")
MIN_CLAUSE_CHARS = 20  # a shorter head ("So,") leaves an audible gap before the rest of its sentence
# characters of its sentence that must have streamed past a clause before the clause is released alone: enough to read
# "so I'll pass you" in them. The model streams about 285 tokens a second (n10c, n10d), so the wait is about 35 ms
CLAUSE_LOOKAHEAD = 40
_PIN_CUE = re.compile(r"(?i)\b(pin|passcode)\b")  # the PIN mask reads past punctuation: never cut after its cue word
# the model announcing a transfer ("I'll pass you to our general help team"); an answer before the transfer is kept
_ANNOUNCES = re.compile(r"(?i)\b(pass|send|put|connect|transfer|hand|tak|mov)\w*\s+(you|your call)\b")
# the model's own goodbye at an end_call call ("Have a great day"); code says the feedback question or the goodbye
_FAREWELLS = re.compile(r"(?i)\b(good ?bye|bye|take care|have a (good|great|nice|lovely|wonderful)\b|thanks?\b|thank you|glad\b|"
                        r"you're welcome|my pleasure)")
_UNSPOKEN = {"transfer": _ANNOUNCES, "end_call": _FAREWELLS}  # the tools whose line code says: the model's own version is not spoken


class Clause(str):
    """A piece that is the head of a sentence, not a whole one."""


class SentenceBuffer:
    def __init__(self, clause: bool = False) -> None:
        self._buf = ""
        self._clause = clause  # until something is released, a clause may be

    def feed(self, text: str) -> list[str]:
        """Add text; return the sentences now complete (punctuation and the whitespace after it kept)."""
        self._buf += text
        out, start = [], 0
        for m in _BOUNDARY.finditer(self._buf):
            out.append(self._buf[start:m.end()])
            start = m.end()
        self._buf = self._buf[start:]
        if self._clause and not out and (k := clause_cut(self._buf, MIN_CLAUSE_CHARS)) and not _PIN_CUE.search(self._buf[:k]):
            if _ANNOUNCES.search(self._buf):
                # kept whole: it is dropped at the transfer call, and a head already playing holds the hand-off back
                # until it ends (2.2 s at the median over the n10c and n10d load runs)
                self._clause = False
            elif len(self._buf) - k >= CLAUSE_LOOKAHEAD:
                out.append(Clause(self._buf[:k]))
                self._buf = self._buf[k:]
        while len(self._buf) > MAX_HOLD_CHARS and (cut := self._safe_cut()):
            out.append(self._buf[:cut])
            self._buf = self._buf[cut:]
        self._clause = self._clause and not out
        return out

    def _safe_cut(self) -> int:
        """The end of the last whitespace run that does not sit between two digits or two digit words (so masking still
        sees a whole number), or 0. A run at the very end of the buffer after a digit could continue: not safe."""
        for m in reversed(list(_SPACE.finditer(self._buf))):
            left = re.search(r"(\w+)[,\-]*$", self._buf[:m.start()])
            right = re.match(r"\w+", self._buf[m.end():])
            if left and is_digit_word(left.group(1)) and (right is None or is_digit_word(right.group())):
                continue
            return m.end()
        return 0

    def flush(self) -> str | None:
        out, self._buf = self._buf, ""
        self._clause = self._clause and not out
        return out or None


class SentenceCheck(Protocol):
    def push(self, sentence: str) -> list[str]:
        """What to release now: [] holds, [sentence] releases it, other text replaces it. A check that judges or counts
        whole sentences also defines push_clause(head), called instead for a sentence's head: the rest comes by push()."""

    def finish(self) -> list[str]:
        """Once, at the end of the reply: the last text to release."""


class FirstClause:
    """In a reply's checks: the first release of the reply may be a clause, so the voice starts sooner. It carries that
    across tool rounds with the other checks; `spoken` says whether the reply is heard at all (not a text chat)."""

    def __init__(self, spoken: Callable[[], bool]) -> None:
        self._spoken, self._used = spoken, False

    def open(self) -> bool:
        return not self._used and self._spoken()

    def push(self, sentence: str) -> list[str]:
        self._used = True
        return [sentence]

    def finish(self) -> list[str]:
        return []


class MaskCheck:
    def __init__(self, keep: Callable[[], Iterable[str]] | None = None, report: Callable[[str], None] | None = None,
                 vocab: Callable[[], Vocab | None] | None = None, issued: Callable[[], frozenset[str]] | None = None) -> None:
        self._issued = issued  # ids the system gave the model on this call and the caller never said (common.speakable_ids), read at check time
        self._vocab = vocab  # the call's sensitivity policy words, read at check time (None: the default)
        self._keep = keep  # the reply's published numbers (guard.public_numbers), read at check time: a search adds passages
        self.report = report  # a guarded agent's audit hook: the speech mask is the first to act on a value, so it reports like the extra mask

    def push(self, sentence: str) -> list[str]:
        v = self._vocab() if self._vocab else None
        out = mask_keeping_numbers(sentence, self._keep() if self._keep else (), lambda t: mask_speech(t, v, self._issued() if self._issued else frozenset()))
        if self.report and out != sentence:  # that a mask fired, never what it hid
            self.report("reply_masked")
            self.report = None
        return [out]

    def finish(self) -> list[str]:
        return []


class TeamNames:
    """A team's internal id in the model's text is replaced by its display title."""

    def __init__(self, titles: dict[str, str]) -> None:
        self._titles = titles
        self._ids = re.compile(r"\b(" + "|".join(map(re.escape, titles)) + r")\b")

    def push(self, sentence: str) -> list[str]:
        return [self._ids.sub(lambda m: self._titles[m[1]], sentence)]

    def finish(self) -> list[str]:
        return []


class CodeSaysOffer:
    """While code owes the caller the offer of a person (deps.offer_due, said after the reply by SynapseAgent.llm_node), a
    question or any sentence naming a person or the team in the model's text is dropped: the caller hears one offer,
    code's, however the model words its reply. A prompt asks the model not to; this makes it so."""
    _ASKS = re.compile(r"\?[\"')\s]*$")
    _PERSON = re.compile(r"\b(team|colleague|specialist|person|someone|somebody|human|agent|representative|advisor|"
                         r"(member of )?staff)s?\b", re.IGNORECASE)

    def __init__(self, due: Callable[[], bool]) -> None:
        self._due = due  # read per sentence: the result that makes the offer due comes mid-reply, in a tool round
        self._head = ""

    def push_clause(self, head: str) -> list[str]:
        if not self._due():
            return [head]
        self._head = head  # judged with the rest of its sentence
        return []

    def push(self, sentence: str) -> list[str]:
        sentence, self._head = self._head + sentence, ""
        return [] if (self._ASKS.search(sentence) or self._PERSON.search(sentence)) and self._due() else [sentence]

    def finish(self) -> list[str]:
        return []


class NoProductClaims:
    """For an agent that cannot search the documents: a sentence stating an amount, a percent, a period, a fee, a limit or a right
    is dropped, since only the bank's documents may say it. A reply left with nothing says the refusal and the offer of a person,
    as a knowledge agent does. A tool call clears the reply so far: the answer after it is judged on its own.
    A first clause that names no caller, no "we" and no claim ("Thanks for waiting on that,") goes on at once, so the voice
    starts early; any other head, and any head with a digit or a number word, is held and judged with the rest of its sentence."""
    _ADDRESSES = re.compile(r"(?i)\b(?:you|your|you're|we|we'll|our|it|they|the)\b")

    def __init__(self) -> None:
        self._head, self._sent, self._dropped, self._said = "", "", False, False

    def push_clause(self, head: str) -> list[str]:
        self._head = head
        if product_claim(head) or self._ADDRESSES.search(head) or has_number(head):
            return []
        self._sent = head  # already on its way: only the rest of the sentence is released by push()
        return [head]

    def push(self, sentence: str) -> list[str]:
        whole, sent, self._head, self._sent = self._head + sentence, self._sent, "", ""
        if product_claim(whole):
            self._dropped = True
            return []
        self._said = self._said or bool(sentence.strip())
        return [whole[len(sent):]] if sent else [whole]

    def tool_call(self) -> list[str]:
        self._dropped = self._said = False
        return []

    def finish(self) -> list[str]:
        refuse, self._dropped, self._said = self._dropped and not self._said, False, False
        return [lines.knowledge_refusal() + " " + lines.HUMAN_OFFER] if refuse else []


class _CheckFailed(Exception):
    pass


def _push(checks: list[SentenceCheck], start: int, text: str, clause: bool = False) -> list[str]:
    """`text` through checks[start:], in order: what check i returns goes into check i + 1."""
    pieces = [text]
    try:
        for check in checks[start:]:
            push = getattr(check, "push_clause", check.push) if clause else check.push
            pieces = [out for p in pieces for out in push(p)]
    except Exception as e:  # the type only: the message may hold the text being checked
        log.warning("output check failed: %s", type(e).__name__)
        raise _CheckFailed from None
    return pieces


def _finish(checks: list[SentenceCheck]) -> list[str]:
    out = []
    for i, check in enumerate(checks):
        try:
            last = check.finish()
        except Exception as e:
            log.warning("output check failed: %s", type(e).__name__)
            raise _CheckFailed from None
        for text in last:
            out += _push(checks, i + 1, text)
    return out


def _tool_call(checks: list[SentenceCheck]) -> list[str]:
    """A tool call ends the step's text: each check that defines tool_call() says what to release, in list order."""
    out = []
    for i, check in enumerate(checks):
        if not (hook := getattr(check, "tool_call", None)):
            continue
        try:
            released = hook()
        except Exception as e:
            log.warning("output check failed: %s", type(e).__name__)
            raise _CheckFailed from None
        for text in released:
            out += _push(checks, i + 1, text)
    return out


def _unspoken(call: str, held: str) -> bool:
    return bool((said := _UNSPOKEN.get(call)) and said.search(held))


def _dropped_from(pieces: list[str], calls: Iterable[str]) -> int | None:
    """The first of a model step's pieces that is not spoken at these tool calls, or None. A transfer drops the text from
    the sentence that announces it on: the caller is leaving, and the next agent answers. Any other call code speaks for
    drops only the last piece, when it is the model's own version of code's line."""
    calls = list(calls)
    if "transfer" in calls and (k := next((i for i, p in enumerate(pieces) if _ANNOUNCES.search(p)), None)) is not None:
        return k
    if pieces and any(_unspoken(c, pieces[-1]) for c in calls):
        return len(pieces) - 1
    return None


def unspoken_tail(text: str, call: str) -> str:
    """The end of one model step's text that `checked_text` drops at a `call` code speaks for. "" when nothing is dropped."""
    buf = SentenceBuffer()
    pieces = [*buf.feed(text), *filter(None, [buf.flush()])]
    k = _dropped_from(pieces, [call])
    return "" if k is None else "".join(pieces[k:])


def checked_reply(text: str, checks: list[SentenceCheck]) -> tuple[str, bool]:
    """One whole reply through the checks as `checked_text` does it: (what is spoken, whether a check changed or dropped any)."""
    buf, out = SentenceBuffer(), []
    try:
        for s in [*buf.feed(text), *filter(None, [buf.flush()])]:
            out += _push(checks, 0, s)
        out += _finish(checks)
    except _CheckFailed:
        return lines.FILTER_APOLOGY, True
    spoken = "".join(out)
    return spoken, spoken != text


async def checked_text(upstream: AsyncIterable[llm.ChatChunk | str | FlushSentinel],
                       checks: list[SentenceCheck], on_filtered: Callable[[], None] | None = None,
                       apology: Callable[[], str] | None = None,
                       noted: Callable[..., None] | None = None) -> AsyncIterator[llm.ChatChunk | str | FlushSentinel]:
    """The reply's text through the checks, sentence by sentence. Tool-call and usage chunks and flush sentinels pass
    through after the text held before them. A sentence that announces a transfer is held, with the text after it, to the
    end of the model's step: at a `transfer` call it is dropped (the tool forbids announcing it, and its wait for that
    speech delays the next agent), otherwise it is spoken then. A goodbye held at an `end_call` call is dropped too
    (code says the feedback question or the goodbye). A failing check drops the rest of the reply and speaks the apology once;
    `on_filtered` is told (no argument: the failure's text never leaves); `apology` gives the line, FILTER_APOLOGY by default.
    `noted(event, calls)` hears "clause" (a head sent early), "held" (an announcement kept back) and "dropped" (held text not
    spoken at those calls), for the turn's trace. An error from upstream propagates. All state is local to this call: replies can overlap."""
    note = noted or (lambda *a: None)
    first = next((c for c in checks if isinstance(c, FirstClause)), None)
    buf = SentenceBuffer(clause=first is not None and first.open())
    held: list[str] = []  # from a sentence that announces a transfer on, until the model's step ends
    it = upstream.__aiter__()
    try:
        async for item in it:
            if isinstance(item, FlushSentinel):
                for piece in [*held, *filter(None, [buf.flush()])]:
                    for out in _push(checks, 0, piece):
                        yield out
                held = []
                yield item
                continue
            text = item if isinstance(item, str) else (item.delta.content if item.delta else None)
            if text:
                for s in buf.feed(text):
                    clause = isinstance(s, Clause)
                    if held or (not clause and _ANNOUNCES.search(s)):
                        if not held:
                            note("held")
                        held.append(str(s))
                        continue
                    released = _push(checks, 0, str(s), clause)
                    for out in released:
                        yield out
                    if clause and released:
                        note("clause")
                        yield FlushSentinel()  # the voice's sentence tokenizer would hold the head until the sentence ends
            if isinstance(item, str):
                continue
            if (item.delta and item.delta.tool_calls) or item.usage:
                pieces, held = [*held, *filter(None, [buf.flush()])], []
                calls = [c.name for c in item.delta.tool_calls] if item.delta and item.delta.tool_calls else []
                drop = _dropped_from(pieces, calls)
                for i, piece in enumerate(pieces):
                    released = _push(checks, 0, piece)  # checked as before, so each check's state stays whole
                    if drop is None or i < drop:
                        for out in released:
                            yield out
                if drop is not None:
                    note("dropped", calls)
                    log.info("output: the model's text before a %s call dropped: code says that line", "/".join(calls))
                d = item.delta
                if item.delta and item.delta.tool_calls:
                    for out in _tool_call(checks):
                        yield out
                yield llm.ChatChunk(id=item.id, usage=item.usage, delta=d and llm.ChoiceDelta(
                    role=d.role, content=None, tool_calls=d.tool_calls, extra=d.extra))
        for piece in [*held, *filter(None, [buf.flush()])]:
            for out in _push(checks, 0, piece):
                yield out
        for out in _finish(checks):
            yield out
    except _CheckFailed:
        if on_filtered is not None:
            on_filtered()
        yield apology() if apology else lines.FILTER_APOLOGY
    finally:
        if aclose := getattr(it, "aclose", None):
            await aclose()
