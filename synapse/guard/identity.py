"""Caller identity in exported text, for the trace exporter's mask_text only: the names and contact details a call already
holds (Known), masked wherever they appear, and the cue and shape patterns of a name, email, phone, postcode, date of birth or
address. What is spoken and what call-state stores never pass through here. There is no name detector: a name said with no
cue, and not known to the call, stays readable."""
import json
import re
from collections.abc import Iterable

from synapse.guard.masks import PATTERNS, SPOKEN_EMAIL

# one fixed token per kind, whatever the length of what it replaces
NAME, PHONE, EMAIL, POSTCODE, DOB, ADDRESS = "[name]", "[phone]", "[email]", "[postcode]", "[dob]", "[address]"
TOKENS = {"name": NAME, "phone": PHONE, "email": EMAIL, "postcode": POSTCODE, "dob": DOB, "address": ADDRESS}

_B, _E = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"  # token edges: a part inside a longer word or an id is no match
_GAP = r"[\s.()\-]{0,3}"  # between the digits of a phone: spaces, dots, dashes, brackets
_PART_SEP = r"[\s.\-]{1,3}"
MIN_PART = 3  # a single name part shorter than this is masked only inside a longer known match
# words a seeded or system name part can be, and that the system says all the time: masked only inside a longer known match
COMMON = frozenset({"demo", "test", "user", "caller", "customer", "bank", "card", "account", "agent", "team", "support"})

# not a name after a cue: function words, small talk, days and months (compared lower case)
STOP = frozenset("""
a an the my your his her their our its this that these those it is was be am are were i me you we they he she him them us
and or but so if then than not no yes yeah ok okay sure fine well just only also too very really still actually basically
here there now today tomorrow tonight later soon again back about after before on in at to for from with of by up down out off
over under into onto please thanks thank hello hi hey good great glad happy sorry afraid calling ringing phoning trying looking
going wondering hoping having getting being speaking talking regarding concerning what who where when why how which
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september october
november december morning afternoon evening night week month year one two three four five six seven eight nine ten
""".split())

_APOS = "'’"
_WORD = rf"[A-Za-z][A-Za-z{_APOS}\-]*"
_CAP = rf"(?:[A-Z][{_APOS}])?[A-Z][a-z]+(?:[A-Z][a-z]+)?(?:-[A-Z][a-z]+)?"  # Marta, O'Neil, McDonald, Smith-Jones
# a cue that names the speaker whatever the case of the name (speech-to-text may write it lower case)
_STRONG = re.compile(rf"(?i:\b(?:my (?:full |first |last |sur)?name(?:'s| is)|the name(?:'s| is)|(?:first |last |sur)name is)[\s:,]+)"
                     rf"({_WORD}(?:\s+{_WORD}){{0,2}})")
# a weaker cue: the name must be Capitalised
_WEAK = re.compile(rf"(?i:\b(?:this is|it is|it's|i am|i'm|call me|calling from|you're (?:speaking|talking) to|you are (?:speaking|talking) to)\s+)"
                   rf"({_CAP}(?:\s+{_CAP}){{0,2}})")
_SPEAKING = re.compile(rf"\b({_CAP}(?:\s+{_CAP})?)(?=\s+speaking\b)")
_HONORIFIC = re.compile(rf"\b(?:Mr|Mrs|Ms|Miss|Mx|Dr)\.?\s+({_CAP}(?:\s+{_CAP})?)")

_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_ORD = r"\d{1,2}(?:st|nd|rd|th)?"
_SPOKEN_YEAR = r"(?:nineteen|two thousand|twenty)(?:[\s-]+(?:and[\s-]+)?[a-z]+){0,2}"
_DATE = (rf"(?:\d{{1,2}}[/.\-]\d{{1,2}}[/.\-]\d{{2,4}}|\d{{4}}-\d{{2}}-\d{{2}}"
         rf"|(?:the\s+)?{_ORD}(?:\s+of)?\s+{_MONTH}\.?,?(?:\s+(?:\d{{2,4}}|{_SPOKEN_YEAR}))?"
         rf"|{_MONTH}\.?\s+(?:the\s+)?{_ORD},?(?:\s+(?:\d{{2,4}}|{_SPOKEN_YEAR}))?)")
_DOB_CUED = re.compile(rf"(?i)(\b(?:born(?:\s+on)?|date of birth|d\.?o\.?b\.?|birthday|birth date)(?:\s+(?:is|was|:))?[\s:,]*){_DATE}")
_BIRTH_YEAR = r"(?:19\d\d|20[01]\d)"  # a full date in a year a caller could be born in; a recent date (a payment's) is no birthday
_DOB_BARE = re.compile(rf"(?i)\b(?:\d{{1,2}}[/.\-]\d{{1,2}}[/.\-]{_BIRTH_YEAR}|{_BIRTH_YEAR}-\d\d-\d\d"
                       rf"|{_ORD}(?:\s+of)?\s+{_MONTH}\.?,?\s+{_BIRTH_YEAR}|{_MONTH}\.?\s+{_ORD},?\s+{_BIRTH_YEAR})(?!\d)")

_PHONES = (PATTERNS["phone"],
           re.compile(r"(?<![\w+])(?:\+|00)[1-9]\d{0,2}(?:[\s.()\-]{0,3}\d){6,12}(?!\d)"),  # international
           re.compile(r"(?<![\w+])0\d{2,4}(?:[\s.\-]{0,2}\d){6,8}(?!\d)"))  # UK national with dots or dashes
_POSTCODE = re.compile(r"\b(?:[A-Z]{1,2}\d[A-Z\d]?|GIR) ?\d[A-Z]{2}\b")
_POSTCODE_CUED = re.compile(r"(?i)(\bpost ?code(?:\s+is)?[\s:,]*)[a-z]{1,2}\d[a-z\d]?\s?\d[a-z]{2}\b")
_STREET = r"(?:street|st|road|rd|avenue|ave|lane|ln|close|drive|dr|way|court|ct|crescent|place|pl|gardens|terrace|grove|square|mews|row|hill)"
_ADDRESS = re.compile(rf"\b\d{{1,4}}[A-Za-z]?,?\s+(?:[A-Z][a-z]+\s+){{1,3}}(?i:{_STREET})\b\.?")
_ADDRESS_CUED = re.compile(r"(?i)(\b(?:i live at|i live on|living at|my address is|the address is|address is|i'm at)\s+)[^,.;!?\n]{3,60}")


def _digits_pattern(d: str) -> str | None:
    """A phone's digits in any spacing, with its UK national and international prefixes."""
    if len(d) < 7:
        return None
    lead = rf"(?:(?:\+|00){_GAP})?"
    if d.startswith(("44", "0")):  # +44 7700 ..., 0044 7700 ..., 07700 ..., +44 (0)7700 ...
        d = d[2:] if d.startswith("44") else d[1:]
        lead = rf"(?:(?:\+|00){_GAP}44{_GAP}(?:\(?0\)?{_GAP})?|0{_GAP})"
    return rf"(?<!\d){lead}" + _GAP.join(d) + r"(?!\d)"


def _name_patterns(name: str) -> list[str]:
    parts = re.findall(rf"[A-Za-z][A-Za-z{_APOS}]*", name)
    if not parts:
        return []
    tok = "|".join(re.escape(p) for p in sorted(set(parts), key=len, reverse=True))
    init = rf"(?-i:[{''.join(sorted({p[0].upper() for p in parts}))}])\.?"  # an initial is a capital: "a demo" is no "Ana Demo"
    either = rf"(?:{tok}|{init})"
    # two or more tokens; each step atomic and bounded, so "M. M. M. ..." cannot backtrack exponentially (the export thread holds the GIL)
    out = [rf"{_B}(?>{either}{_PART_SEP}){{1,4}}(?:{tok}){_E}", rf"{_B}(?:{tok})(?>{_PART_SEP}{either}){{1,4}}{_E}"]
    for p in set(parts):
        if len(p) >= MIN_PART:
            out.append(_B + r"[\s.\-]{1,2}".join(map(re.escape, p)) + _E)  # spelled out: L-I-N-D-Q-V-I-S-T
            if p.lower() not in COMMON:
                out.append(rf"{_B}{re.escape(p)}{_E}")
    return out


def _literal(value: str) -> str:
    return _B + r"\s+".join(map(re.escape, value.split())) + _E


def kind_of(value: str) -> str:
    """A string's kind when its source does not say: an email, a phone (seven digits or more, little else) or a name."""
    if "@" in value:
        return "email"
    d = re.sub(r"\D", "", value)
    return "phone" if len(d) >= 7 and len(d) >= len(re.sub(r"[\s+().\-]", "", value)) - 1 else "name"


def _clean(items) -> frozenset:
    return frozenset((k, v.strip()) for k, v in items if isinstance(v, str) and len(v.strip()) >= 2)


class IdentityUnavailable(Exception):
    """A call's identity could not be collected: its text is withheld, never exported unmasked."""


class Known:
    """One call's identity strings, compiled once per change. Immutable: add returns a new one, so the export thread reads
    either the old matcher or the new one. broken: a source of the call could not be read, so its text is never exported."""

    def __init__(self, items: Iterable[tuple[str, str]] = (), broken: bool = False):
        self.items, self.broken = _clean(items), broken
        groups: dict[str, list[str]] = {}
        for kind, value in self.items:
            kind = kind or kind_of(value)
            if kind == "name":
                pats = _name_patterns(value)
            elif kind == "phone":
                pats = [p] if (p := _digits_pattern(re.sub(r"\D", "", value))) else []
            elif kind == "email":
                local = value.split("@")[0]
                pats = [_literal(value)] + ([_literal(local)] if len(local) >= MIN_PART else [])
            else:
                pats = [_literal(value)] if len(value) >= 4 else []
            groups.setdefault(TOKENS.get(kind, NAME), []).extend(pats)
        order = sorted(groups, key=lambda t: (t != EMAIL, t != PHONE))  # an email before a name part inside it
        self.rules = [(re.compile("|".join(sorted(set(groups[t]), key=len, reverse=True)), re.I), t) for t in order if groups[t]]

    def add(self, items: Iterable[tuple[str, str]]) -> "Known":
        new = _clean(items)
        return self if new <= self.items else Known(self.items | new, self.broken)

    def mask(self, text: str) -> str:
        if self.broken:
            raise IdentityUnavailable
        for rule, token in self.rules:
            text = rule.sub(token, text)
        return text


def _named(m: re.Match, learned: list[str]) -> str:
    """The cue's name tokens up to the first word that cannot be a name, as [name]; the rest kept."""
    words = m.group(1).split()
    take = 0
    for w in words:
        if w.lower().strip("'’") in STOP or w.lower().endswith(("ly", "ing")):
            break
        take += 1
    if not take:
        return m.group()
    learned.extend(w for w in words[:take] if len(w) >= MIN_PART and w.lower() not in COMMON)
    start, end = m.start(1) - m.start(), m.end(1) - m.start()
    rest = m.group(1)[len(" ".join(words[:take])):] if m.group(1).startswith(" ".join(words[:take])) else ""
    return m.group()[:start] + NAME + rest + m.group()[end:]


def mask_patterns(text: str) -> tuple[str, list[str]]:
    """Every shape and cue rule, in order. Returns the text and the names the cues caught (the call learns them)."""
    learned: list[str] = []
    text = SPOKEN_EMAIL.sub(EMAIL, PATTERNS["email"].sub(EMAIL, text))
    text = _DOB_BARE.sub(DOB, _DOB_CUED.sub(lambda m: m.group(1) + DOB, text))
    for p in _PHONES:
        text = p.sub(PHONE, text)
    text = _POSTCODE.sub(POSTCODE, _POSTCODE_CUED.sub(lambda m: m.group(1) + POSTCODE, text))
    text = _ADDRESS.sub(ADDRESS, _ADDRESS_CUED.sub(lambda m: m.group(1) + ADDRESS, text))
    for rule in (_STRONG, _WEAK, _HONORIFIC, _SPEAKING):
        text = rule.sub(lambda m: _named(m, learned), text)
    return text, learned


def mask_identity(text: str, known: Iterable[Known] = ()) -> tuple[str, list[str]]:
    """The call's known strings first (each with its own token), then the patterns."""
    for k in known:
        text = k.mask(text)
    return mask_patterns(text)


_KEY_KINDS = ((re.compile(r"(?:full_?|first_?|last_?|given_?|family_?|customer_?|display_?|(?:account_?)?holder_?)?name|surname|(?:account_?)?holder", re.I), "name"),
              (re.compile(r"e_?mail(?:_?address)?", re.I), "email"),
              (re.compile(r"(?:phone|mobile|telephone|tel|contact)(?:_?number)?", re.I), "phone"),
              (re.compile(r"post_?code|zip(?:_?code)?", re.I), "postcode"),
              (re.compile(r"dob|date_?of_?birth|birth_?date", re.I), "dob"),
              (re.compile(r"(?:home_?)?address(?:_?line_?\d)?|street", re.I), "address"))


def identity_fields(node, out: list | None = None) -> list[tuple[str, str]]:
    """The (kind, value) pairs under identity keys of a tool result (a dict, a list, or their JSON text), at any depth."""
    out = [] if out is None else out
    if isinstance(node, str):
        try:
            node = json.loads(node)
        except ValueError:
            return out
    if isinstance(node, dict):
        for k, v in node.items():
            kind = next((kind for rule, kind in _KEY_KINDS if isinstance(k, str) and rule.fullmatch(k)), None)
            if kind and isinstance(v, str):
                out.append((kind, v))
            elif isinstance(v, dict | list):
                identity_fields(v, out)
    elif isinstance(node, list):
        for v in node:
            identity_fields(v, out)
    return out
