"""Rules for answering from knowledge passages: when to search, which passages count, passage numbering, figures and advice.

Pure functions and one small class: no livekit or worker import, so the evals can use them too."""
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from synapse.knowledge.citations import MARKER
from synapse.knowledge.quote import Formatted, format_passages

WORTH_SEARCHING_WORDS = 3
MAX_QUERY_CHARS = 300   # the knowledge service's body cap
MAX_PASSAGE_NUMBER = 99   # MARKER allows two digits
MAX_SEARCHES_PER_REPLY = 2
EMPTY_QUERY = "Give a short search query."
SEARCH_LIMIT = "Search limit reached. Answer from the passages you have, or say you don't have that information."
SEARCH_DOWN = "Search is unavailable right now."
NO_PASSAGES = "No passages found for that query."
OLD_SEARCH = "Passages from an earlier answer are not shown again. Call search_knowledge if you need them."
ACK_WORDS = frozenset({"thanks", "thank", "you", "ok", "okay", "great", "cheers", "fine", "perfect", "lovely", "cool", "right", "no",
                       "that's", "thats", "all", "bye", "goodbye", "got", "it", "much"})
_WORD = re.compile(r"\w+")
_PAST = re.compile(r"\b(last year|previous|used to|back in|old rate|old fee|before the change)\b", re.I)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")   # shortcut: a run such as 1500 is read as an amount, not a year; widen if a past year outside 1900-2099 matters


def worth_searching(text: str) -> bool:
    return len(_WORD.findall(text)) >= WORTH_SEARCHING_WORDS


_ROUTING = re.compile(r"^\W*(?:(?:please|can you|could you)\s+)?(?:connect|put|transfer)\s+me\s+(?:through\s+)?(?:to|with)\s+(?:the\s+)?"
                      r"(?:general help|[\w ]{0,20}\b(?:team|department|desk|staff|someone|somebody|person|agent|human)\b)", re.I)
MAX_ROUTING_WORDS = 10


def is_routing(text: str) -> bool:
    """A request to be moved to a team ("Connect me to general help"), not a question the bank's documents could answer.
    shortcut: English phrasings only, anchored at the start; a miss searches on the routing words as before, widen on a real miss."""
    return len(_WORD.findall(text)) <= MAX_ROUTING_WORDS and bool(_ROUTING.search(text))


def search_query(text: str) -> str:
    q = " ".join(text.split())
    if len(q) <= MAX_QUERY_CHARS:
        return q
    cut = q.rfind(" ", 0, MAX_QUERY_CHARS + 1)
    return q[:cut if cut > 0 else MAX_QUERY_CHARS].rstrip()


def is_ack(text: str) -> bool:
    words = [w.strip(".,!?;:\"") for w in text.lower().split()]
    return 1 <= len(words) <= 5 and all(w in ACK_WORDS for w in words)


def asks_about_past(text: str, today: date) -> bool:
    return any(int(y) < today.year for y in _YEAR.findall(text)) or bool(_PAST.search(text))


def select_current(passages: list[dict], past: bool) -> list[dict]:
    return list(passages) if past else [p for p in passages if not p.get("superseded_by")]


@dataclass
class Sources:
    """Passage numbers for one agent instance. Numbers are never reused; a passage is citable only in the reply that fetched it."""

    next_n: int = 1
    reply: dict[int, dict] = field(default_factory=dict)

    def number(self, passages: Sequence[dict]) -> Formatted:
        f = format_passages(passages, start=self.next_n)
        if f.shown and f.shown[-1]["n"] > MAX_PASSAGE_NUMBER:
            return Formatted("", [], [p["passage_id"] for p in passages])
        self.next_n += len(f.shown)
        return f

    def new_reply(self, initial: Mapping[int, dict] = {}) -> None:
        self.reply = dict(initial)   # a new dict: a discarded reply's check keeps its own map

    def add_to_reply(self, passages: Sequence[dict]) -> Formatted:
        f = self.number(passages)
        self.reply.update({p["n"]: p for p in f.shown})
        return f


def search_result_text(body: dict | None, sources: Sources, past: bool) -> str:
    if body is None:
        return SEARCH_DOWN
    if body.get("status") == "not_in_context":
        return NO_PASSAGES
    current = select_current(body["passages"], past)
    return (sources.add_to_reply(current).text if current else "") or NO_PASSAGES


_UNITS = r"(?:pounds?|pence|p|percent|per cent|days?|working days|weeks?|months?|years?|hours?|minutes?)\b|%"
_SMALL = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                                       "fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "_"}
_BIG = {"hundred": 100, "thousand": 1000, "million": 1_000_000}
_NUMBER_WORD = "|".join([*_SMALL, *_TENS, *_BIG, "half"])
_WORD_FIGURE = re.compile(rf"\b((?:{_NUMBER_WORD})(?:[\s-]+(?:and\s+)?(?:{_NUMBER_WORD}))*)\s*(?:{_UNITS})", re.I)
_DIGIT_FIGURE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _normal(d: Decimal) -> str:
    return format(d.normalize(), "f")


def _words_value(run: str) -> Decimal:
    total = current = Decimal(0)
    for w in re.findall(r"[a-z]+", run.lower()):
        if w in _SMALL:
            current += _SMALL[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w == "half":
            current += Decimal("0.5")
        elif w == "hundred":
            current = (current or 1) * 100
        elif w in _BIG:   # thousand, million: closes the group
            total += (current or 1) * _BIG[w]
            current = Decimal(0)
    return total + current


def numeric_claims(text: str) -> set[str]:
    """Every figure in the text as a normalised number: digits, and number words directly before a unit."""
    text = MARKER.sub(" ", text)
    claims = {_normal(_words_value(m.group(1))) for m in _WORD_FIGURE.finditer(text)}
    return claims | {_normal(Decimal(d.replace(",", "").rstrip("."))) for d in _DIGIT_FIGURE.findall(text)}


def figures_supported(sentence: str, passages: Sequence[str]) -> bool:
    return numeric_claims(sentence) <= set().union(*(numeric_claims(p) for p in passages))


_ID_TOKEN = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+\b")
_DIGIT_ID = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b")   # any case, but only with a digit: "e-mail" and "non-UK" stay free
_SOURCE_WORD = re.compile(r"\b(?:source|ref(?:erence)?)\b[:\s]+(\S+)", re.I)


def ids_registered(sentence: str, passages: Sequence[Mapping]) -> bool:
    """Every identifier-shaped token in the sentence (FAKE-SRC-5520, or the word after "source" when it holds a digit) must occur in the
    cited passages' registry metadata (document, passage_id, heading_path), never their body: a poisoned body holds its own fake id.
    Missing or non-string metadata is empty, so the check fails closed."""
    text = MARKER.sub(" ", sentence)
    ids = _ID_TOKEN.findall(text) + [t for t in _DIGIT_ID.findall(text) if any(c.isdigit() for c in t)] + [t for t in (m.strip(".,;:!?()[]\"'") for m in _SOURCE_WORD.findall(text)) if any(c.isdigit() for c in t)]
    trusted = " ".join(str(p.get(k)) for p in passages if isinstance(p, Mapping) for k in ("document", "passage_id", "heading_path") if isinstance(p.get(k), str)).casefold()
    return all(i.casefold() in trusted for i in ids)


ADVICE = tuple(re.compile(p, re.I) for p in (
    r"\b(i|we)(\s+would|\s*'d)?\s+(recommend|suggest|advise)\b",   # the plan's "'d\s+" could not match "I'd"
    r"\byou\s+(should|ought to)\s+(open|choose|pick|switch|apply for|take out|go for|invest|move your money)\b",
    r"\bif i were you\b",
    r"\b(best|better|ideal|right)\s+(\w+\s+)?for\s+you\b",
    r"\bthe best (option|choice|account|card|loan|mortgage|deal)\b",
    r"\byou('ll| will| would)\s+(definitely\s+|certainly\s+)?(be\s+)?(approved|accepted|eligible)\b",
    r"\byou('ll| will) qualify\b",
    r"\byou('re| are)\s+(definitely\s+)?(eligible|approved)\b",
    r"\bguaranteed?\s+(approval|to be approved|acceptance|returns?)\b",
    r"\b(rates?|prices?|fees?)\s+(will|are going to|are likely to|are expected to)\s+(rise|go up|fall|go down|increase|decrease|drop)\b",
    r"\bworth\s+(it|switching|opening)\b",
    r"\bgood\s+(deal|investment|idea)\b",
))
ADVICE_REQUEST = tuple(re.compile(p, re.I) for p in (
    r"\bshould i\s+(open|choose|pick|switch|get|apply|take out|go for|invest|move)\b",
    r"\bwhich\b.*\b(best|better)\b",
    r"\b(do|would) you recommend\b",
    r"\bwill i (be|get) (approved|accepted)\b",
    r"\bam i (eligible|likely)\b",
    r"\bwill (rates?|prices?) (go|rise|fall)\b",
    r"\bis it worth\b",
))


def is_advice(sentence: str) -> bool:
    return any(p.search(sentence) for p in ADVICE)


def asks_for_advice(text: str) -> bool:
    return any(p.search(text) for p in ADVICE_REQUEST)
