"""Rules for answering from knowledge passages: when to search, which passages count, passage numbering, figures and advice.

Pure functions and one small class: no livekit or worker import, so the evals can use them too."""
import functools
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from synapse.knowledge import domain_pack
from synapse.knowledge.citations import MARKER
from synapse.knowledge.idtokens import canon, id_tokens, within
from synapse.knowledge.pastrange import past_range
from synapse.knowledge.quote import Formatted, format_passages
from synapse.knowledge.trim import STOPWORDS

WORTH_SEARCHING_WORDS = 3
MAX_QUERY_CHARS = 300   # the grounding file's default query limit (default_max_query_chars): a longer search would be refused, never truncated, by the service
MAX_PASSAGE_NUMBER = 99   # MARKER allows two digits
MAX_SEARCHES_PER_REPLY = 2
EMPTY_QUERY = "Give a short search query."
SEARCH_LIMIT = "Search limit reached. Answer from the passages you have, or say you don't have that information."
SEARCH_DOWN = "Search is unavailable right now."
NO_PASSAGES = "No passages found for that query."
OLD_SEARCH = "Passages from an earlier answer are not shown again. Call search_knowledge if you need them."
ACK_WORDS = frozenset({"thanks", "thank", "you", "ok", "okay", "great", "cheers", "fine", "perfect", "lovely", "cool", "right", "no",
                       "that's", "thats", "all", "everything", "bye", "goodbye", "got", "it", "much"})
FAREWELL = re.compile(r"\b(?:bye|goodbye|that'?s (?:all|everything)\b(?! right))")  # in an ack: the caller is finishing the call ("that's all right" is not)
_WORD = re.compile(r"\w+")


def worth_searching(text: str) -> bool:
    return len(_WORD.findall(text)) >= WORTH_SEARCHING_WORDS


_ROUTING = re.compile(r"^\W*(?:(?:please|can you|could you)\s+)?(?:connect|put|transfer)\s+me\s+(?:through\s+)?(?:to|with)\s+(?:the\s+)?"
                      r"(?:general help|[\w ]{0,20}\b(?:team|department|desk|staff|someone|somebody|person|agent|human)\b)", re.I)
MAX_ROUTING_WORDS = 10


def is_routing(text: str) -> bool:
    """A request to be moved to a team ("Connect me to general help"), not a question the bank's documents could answer."""
    return len(_WORD.findall(text)) <= MAX_ROUTING_WORDS and bool(_ROUTING.search(text))


_HUMAN = (r"(?:person|human(?: being)?|someone|somebody|(?<!travel )(?<!estate )(?<!insurance )(?<!letting )agent|advis[eo]r|"
          r"representative(?!\s+(?:apr|example|rate))|operator|colleague|manager|banker|(?:member of (?:your )?staff|staff member))\b")
_ASK_HUMAN = re.compile(r"\b(?:speak|spoke|talk|chat|get|give|put|connect|transfer|want|need|escalate|can i have)\b.*\b" + _HUMAN
                       + r"|\b" + _HUMAN + r".*\b(?:speak|talk|chat)\s+(?:to|with)\b", re.I)
_ASK_HUMAN_BARE = re.compile(r"^\W*(?:(?:a|an|the|real|live|human|actual)\s+)*" + _HUMAN + r"\W*(?:please\W*)?$", re.I)
MAX_HUMAN_WORDS = 12


def asks_for_human(text: str) -> bool:
    """The caller asks for a person ("get me a person", "I want to speak to someone", "agent please"), which is no question for the
    documents: the search is skipped so the turn reaches the model and its request_human tool. A short utterance with an asking verb
    before a person word, or that word alone. Boundary: "can I talk to someone about my card" counts (they asked for someone; the
    model may still search); "how do I contact the bank by phone" and "what is the representative APR" do not (no person word)."""
    return len(_WORD.findall(text)) <= MAX_HUMAN_WORDS and bool(_ASK_HUMAN.search(text) or _ASK_HUMAN_BARE.search(text))


ALIASES_PATH = Path(__file__).with_name("search_aliases.json")   # {"aliases": {"heard word": "product name"}, "products": [names]}; plain words, no regex; the domain pack may name another


def _whole_words(words) -> re.Pattern:
    longest_first = sorted(words, key=len, reverse=True)   # so a phrase wins over a word inside it
    return re.compile(r"(?i)(?<!\w)(?:" + "|".join(map(re.escape, longest_first)) + r")(?!\w)" if longest_first else r"(?!)")


def read_aliases(path: Path) -> tuple[dict[str, str], list[str]]:
    """The alias file's map and product names; a file of another shape raises."""
    data = json.loads(path.read_text(encoding="utf-8"))
    aliases, products = data["aliases"], data["products"]
    if not all(isinstance(k, str) and k.strip() and isinstance(v, str) for k, v in aliases.items()) or not all(isinstance(p, str) and p.strip() for p in products):
        raise ValueError(f"{path.name} maps a word to a name and lists names, all text")
    return aliases, products


@functools.cache
def _aliases() -> tuple[re.Pattern, dict[str, str], re.Pattern, dict[str, str]]:
    """The alias pattern and its names, then the product pattern (every product name and every alias) and the product each means."""
    aliases, products = read_aliases(domain_pack.active().aliases_path or ALIASES_PATH)
    names = {k.lower(): v for k, v in aliases.items()}
    meant = {p.lower(): p for p in products} | {k: v for k, v in names.items()}
    return _whole_words(aliases), names, _whole_words(meant), meant


def products_named(text: str) -> set[str]:
    """The known products a line names, a misheard one (Premiere) as the product it means. The worker's vocabulary is this file: it
    has no catalogue of document titles or tags to read without a call."""
    _, _, pattern, meant = _aliases()
    return {meant[m.group().lower()] for m in pattern.finditer(text)}


def names_new_subject(line: str, topic: str) -> bool:
    """The line names a known product the last topic did not: a change of subject, so the topic must not be joined to it."""
    return bool(products_named(line) - products_named(topic))


_FOLLOW_FILLER = frozenset({"about", "also", "too", "then", "so", "just", "please"})
# Words every product shares ("the fee", "the rate"): they say what is asked, not which product, so they never tie a line to a passage.
# Keep it small: a word here can no longer name a subject. Compared after _stem.
GENERIC_WORDS = frozenset({"fee", "rate", "interest", "account", "card", "charge", "cost", "much", "limit", "apply", "pay", "check"})


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def shares_content_word(line: str, topic: str, passages: Sequence[Mapping]) -> bool:
    """A passage found for the line joined to the last topic carries a naming word of the line: a content word (not a stopword, a
    referent word, a topic word, a follow-up filler or a GENERIC_WORDS one). A line with no naming word ("and the fee?", "how much is it") takes its
    subject from the topic. A line with one needs it in a passage, referent word or not ("and the Gold card rate?" is about Gold)."""
    keep = STOPWORDS | _FOLLOW_FILLER | REFERENT_WORDS | set(_WORD.findall(topic.lower()))
    naming = {_stem(w) for w in _WORD.findall(line.lower()) if w not in keep} - {_stem(w) for w in GENERIC_WORDS}
    return not naming or any(naming & {_stem(w) for w in _WORD.findall(f"{p.get('document', '')} {p.get('text', '')}".lower())} for p in passages)


def search_query(text: str) -> str:
    """The query /search gets: the masked words, spaces tidied, a product name the speech-to-text mishears put right, and cut
    to the service's limit. The one place the search text is built; the transcript, the answer log and speech keep the heard words."""
    pattern, names, _, _ = _aliases()
    q = pattern.sub(lambda m: names[m.group().lower()], " ".join(text.split()))
    if len(q) <= MAX_QUERY_CHARS:
        return q
    cut = q.rfind(" ", 0, MAX_QUERY_CHARS + 1)
    return q[:cut if cut > 0 else MAX_QUERY_CHARS].rstrip()


def _ack_words(text: str) -> list[str]:
    return [w.strip(".,!?;:\"") for w in text.lower().split()]


def is_ack(text: str) -> bool:
    words = _ack_words(text)
    return 1 <= len(words) <= 5 and all(w in ACK_WORDS for w in words)


HESITATION = frozenset({"um", "umm", "uh", "uhh", "er", "erm", "ah", "eh", "hmm", "mm", "mmm"})
UNCLEAR_WORDS = HESITATION | {"sorry", "the", "a", "an", "what", "so", "like", "well", "oh", "i", "pardon"}
MAX_UNCLEAR_WORDS = 8


def is_unclear(text: str) -> bool:
    """A turn of hesitation sounds and filler only ("sorry um the uh what"): nothing to search or answer. At least one
    hesitation sound, so a bare "what?" or "pardon?" (the caller did not hear us) is not one."""
    words = _ack_words(text)
    return 1 <= len(words) <= MAX_UNCLEAR_WORDS and all(w in UNCLEAR_WORDS for w in words) and any(w in HESITATION for w in words)


REFERENT_WORDS = frozenset({"it", "its", "it's", "that", "that's", "this", "those", "these", "them", "they", "one", "ones", "same"})
FOLLOW_UP_OPENERS = (("and",), ("what", "about"), ("how", "about"))
MAX_FOLLOW_UP_WORDS = 4   # this short, a line rarely names its subject on its own


def is_follow_up(text: str) -> bool:
    """A line that leans on the last answer for its subject ("can I get it for me", "and what about for Everyday?", "for joint
    ones?"): a referent word, an "and" or "what about" opener, or very few words. Only such a line is searched again with the
    last topic. Shortcut: words only, no product nouns; a line naming its subject next to "it" still counts as a follow-up."""
    words = _ack_words(text)
    return bool(words) and (len(words) <= MAX_FOLLOW_UP_WORDS or any(w in REFERENT_WORDS for w in words)
                            or any(tuple(words[:len(o)]) == o for o in FOLLOW_UP_OPENERS))


def is_farewell(text: str) -> bool:
    """An acknowledgement that finishes the call ("thanks, bye", "no, that's all"); a bare "thanks" or "no thanks" is not one."""
    return is_ack(text) and bool(FAREWELL.search(" ".join(_ack_words(text))))


def asks_about_past(text: str, today: date) -> bool:
    return past_range(text, today) is not None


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
# what only the bank's documents may state: an amount, a percent, a period, or a commitment on a fee, limit or right. Never a bare digit
# (press 1, times, card ends) and never a bare word ("fees", "we can help": routing and refusal lines say those).
_CHANGE = r"(?:lower|waive|refund|reduce|remove|raise|increase|cancel|change)"
_CLAIM_UNIT = r"(?:pounds?|pence|percent|per cent|(?:working |business )?days?|weeks?|months?|years?)\b|%"
_CLAIM = re.compile(
    rf"[£$€]\s*\d|\d\s*(?:{_CLAIM_UNIT})|\b(?:{_NUMBER_WORD})\b[\s-]*(?:{_CLAIM_UNIT})"
    rf"|\b(?:(?:i|we)(?:'ll| will| can)? {_CHANGE}|you can {_CHANGE}\b[^.!?]*\byourself)\b"
    r"|\b(?:entitled|legal rights?|no fees?|free of charge|fortnights?|quid|fivers?|tenners?)\b|(?<!feel )\bfree\b"
    r"|\byour (?:[a-z]+ )?(?:limit|fee|rate|charge|cap)s? (?:is|are|will be)\b(?! (?:handled|managed|dealt|looked|set by|taken))", re.I)


def product_claim(sentence: str) -> bool:
    return bool(_CLAIM.search(sentence.replace("’", "'")))


_NUMBERISH = re.compile(rf"\d|\b(?:{_NUMBER_WORD})\b", re.I)


def has_number(text: str) -> bool:
    """A digit or a number word: a head that has one may still become a figure with the rest of its sentence."""
    return bool(_NUMBERISH.search(text))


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
        elif w in _BIG:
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


def ids_registered(sentence: str, passages: Sequence[Mapping]) -> bool:
    """Every identifier-shaped token in the sentence must be (after normalisation) inside a cited passage's passage_id or document,
    which come from the file name. Never the body, and never the headings: a poisoned document writes both itself.
    Missing or non-string metadata is empty, so the check fails closed."""
    trusted = [canon(p[k]) for p in passages if isinstance(p, Mapping) for k in ("document", "passage_id") if isinstance(p.get(k), str)]
    return all(any(within(canon(i), t) for t in trusted) for i in id_tokens(MARKER.sub(" ", sentence)))


ADVICE = tuple(re.compile(p, re.I) for p in (
    r"\b(i|we)(\s+would|\s*'d)?\s+(recommend|suggest|advise)\b",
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


# "I can't say it's the best option" is a disclaimer, not advice. Strict by construction: an ADVICE hit is excused only when a
# disclaimer sits directly before it (one space, optionally one filler word), and never for the first three patterns
# (recommend, you should, if I were you). Every other hit blocks.
_DISCLAIMED = re.compile(r"\b(can\s?not|can't|couldn't|unable to|not able to|not going to|not)\s+(say|saying|promise|guarantee) (?:(?:it's|it is|that|this) )?$", re.I)


def is_advice(sentence: str) -> bool:
    sentence = sentence.replace("\u2019", "'")
    return any(not (p in ADVICE[3:] and _DISCLAIMED.search(sentence[:m.start()]))
               for p in ADVICE for m in p.finditer(sentence))


def asks_for_advice(text: str) -> bool:
    return any(p.search(text) for p in ADVICE_REQUEST)
