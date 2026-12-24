"""Caller identity in exported text, for the trace exporter's mask_text only: the names and contact details a call already
holds (Known), masked wherever they appear, and the cue and shape patterns of a name, email, phone, postcode, date of birth or
address. What is spoken and what call-state stores never pass through here. There is no name detector: a name said with no
cue, and not known to the call, stays readable."""
import json
import re
from collections.abc import Iterable
from pathlib import Path

from synapse.guard import _normalise
from synapse.guard.masks import PATTERNS, SPOKEN_EMAIL

# one fixed token per kind, whatever the length of what it replaces
NAME, PHONE, EMAIL, POSTCODE, DOB, ADDRESS = "[name]", "[phone]", "[email]", "[postcode]", "[dob]", "[address]"
TOKENS = {"name": NAME, "phone": PHONE, "email": EMAIL, "postcode": POSTCODE, "dob": DOB, "address": ADDRESS}

_B, _E = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"  # token edges: a part inside a longer word or an id is no match
_GAP = r"[\s.()\-]{0,3}"  # between the digits of a phone: spaces, dots, dashes, brackets
_PART_SEP = r"[\s.\-]{1,3}"
MIN_PART = 3  # a single name part shorter than this is masked only inside a longer known match
LEARN_MAX = 16  # names one call may learn from its caller's cues: the rest are still masked where the cue is, never learned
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


def _brand_words() -> frozenset[str]:
    """The bank's own words, never a name after a cue and never learned: Synapse, Bank, and every word of the knowledge
    service's product list (knowledge/search_aliases.json, the one place to add one)."""
    words = {"synapse", "bank"}
    try:
        products = json.loads((Path(__file__).parent.parent / "knowledge" / "search_aliases.json").read_text())["products"]
        words |= {w.lower() for p in products for w in p.split()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # the two fixed words still apply
    return frozenset(words)


BRANDS = _brand_words()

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
# any case, spaced, unspaced or one letter at a time; an inward part that reads as an ordinal, a time or a unit is no postcode
_POSTCODE = re.compile(r"(?i)(?<![A-Za-z0-9])(?:[a-z] ?){1,2}\d ?(?:[a-z\d] ?)?\d ?(?!(?:st|nd|rd|th|am|pm|kg|km|ml|mg|mb|gb)(?![a-z]))[a-z] ?[a-z](?![A-Za-z0-9])")
_POSTCODE_CUED = re.compile(r"(?i)(\bpost ?code(?:\s+is)?[\s:,]*)[a-z]{1,2}\d[a-z\d]?\s?\d[a-z]{2}\b")
_STREET = r"(?:street|st|road|rd|avenue|ave|lane|ln|close|drive|dr|way|court|ct|crescent|place|pl|gardens|terrace|grove|square|mews|row|hill)"
_ADDRESS = re.compile(rf"\b\d{{1,4}}[A-Za-z]?,?\s+(?:[A-Z][a-z]+\s+){{1,3}}(?i:{_STREET})\b\.?")
_ADDRESS_CUED = re.compile(r"(?i)(\b(?:i live at|i live on|living at|my address is|the address is|address is|i'm at)\s+)[^,.;!?\n]{3,60}")


_DOT = r"(?:\s*\.\s*|\s+dot\s+|\s*[(\[]\s*dot\s*[)\]]\s*)"
_AT = r"(?:\s+at\s+|\s*[(\[]\s*at\s*[)\]]\s*)"
# "jane at example dot com", "jane (at) example (dot) com": the whole address, local part to top-level domain
_SPOKEN = re.compile(rf"(?i)(?<![\w.])\w{{1,32}}(?:{_DOT}\w{{1,32}}){{0,3}}{_AT}[a-z0-9-]{{1,63}}(?:{_DOT}[a-z0-9-]{{1,63}}){{0,4}}{_DOT}[a-z]{{2,10}}(?![\w-])")


def mask_emails(text: str) -> str:
    return _SPOKEN.sub(EMAIL, SPOKEN_EMAIL.sub(EMAIL, PATTERNS["email"].sub(EMAIL, text)))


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
    plural = rf"(?:['’]?s)?"  # the Smiths, Smiths account
    out = [rf"{_B}(?>{either}{_PART_SEP}){{1,4}}(?:{tok}){plural}{_E}", rf"{_B}(?:{tok})(?>{_PART_SEP}{either}){{1,4}}{_E}"]
    long = [p for p in set(parts) if len(p) >= 2]
    out += [rf"{_B}{re.escape(a)}[._]?{re.escape(b)}{plural}{_E}" for a in long for b in long if a != b]  # JaneSmith, jane.smith
    for p in set(parts):
        if len(p) >= MIN_PART:
            out.append(_B + r"[\s.\-]{1,2}".join(map(re.escape, p)) + _E)  # spelled out: L-I-N-D-Q-V-I-S-T
            if p.lower() not in COMMON:
                out.append(rf"{_B}{re.escape(p)}{plural}{_E}")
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
    """Values as the exported text is read: normalised as mask_text normalises it (NFKC, no format characters)."""
    return frozenset((k, n) for k, v in items if isinstance(v, str) and len(n := _normalise(v).strip()) >= 2)


class IdentityUnavailable(Exception):
    """A call's identity could not be collected: its text is withheld, never exported unmasked."""


class Known:
    """One call's identity strings. Immutable: add returns a new one, so the export thread reads either the old one or the new.
    The matcher is compiled on first use, so several notes between two exports compile once. broken: a source of the call could
    not be read, so its text is never exported; what it knew is kept. learned: how many names its caller's cues added."""

    def __init__(self, items: Iterable[tuple[str, str]] = (), broken: bool = False, learned: int = 0):
        self.items, self.broken, self.learned = _clean(items), broken, learned
        self._rules: list | None = None

    def add(self, items: Iterable[tuple[str, str]], learned: bool = False) -> "Known":
        new = _clean(items) - self.items
        if learned:
            new = frozenset(sorted(new)[:max(0, LEARN_MAX - self.learned)])
        return Known(self.items | new, self.broken, self.learned + len(new) * learned) if new else self

    def marked_broken(self) -> "Known":
        return Known(self.items, True, self.learned)

    @property
    def rules(self) -> list:
        if self._rules is None:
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
            self._rules = [(re.compile("|".join(sorted(set(groups[t]), key=len, reverse=True)), re.I), t) for t in order if groups[t]]
        return self._rules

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
        if (b := w.lower().strip("'’")) in STOP or b in BRANDS or b.endswith(("ly", "ing")):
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
    text = mask_emails(text)
    text = _DOB_BARE.sub(DOB, _DOB_CUED.sub(lambda m: m.group(1) + DOB, text))
    for p in _PHONES:
        text = p.sub(PHONE, text)
    text = _POSTCODE.sub(POSTCODE, _POSTCODE_CUED.sub(lambda m: m.group(1) + POSTCODE, text))
    text = _ADDRESS.sub(ADDRESS, _ADDRESS_CUED.sub(lambda m: m.group(1) + ADDRESS, text))
    for rule in (_STRONG, _WEAK, _HONORIFIC, _SPEAKING):
        text = rule.sub(lambda m: _named(m, learned), text)
    return text, learned


def mask_identity(text: str, known: Iterable[Known] = ()) -> tuple[str, list[str]]:
    """Emails first (a known name part must not split one), then the call's known strings, then the other patterns."""
    text = mask_emails(text)
    for k in known:
        text = k.mask(text)
    return mask_patterns(text)


def _key(k: str) -> str:
    """customerName, Customer-Name and customer_name all read customer_name."""
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", k).lower()).strip("_")


# the caller's own record: a bare "name" counts only directly under one of these (or at the top of a result, the record itself)
CALLER_PARENTS = frozenset({"customer", "caller", "holder", "account_holder", "person", "user", ""})
_NAME_KEYS = frozenset({"full_name", "first_name", "last_name", "middle_name", "given_name", "given_names", "family_name", "surname",
                        "customer_name", "caller_name", "display_name", "account_holder", "account_holder_name", "holder_name"})
_PHONE_KEYS = frozenset({"phone", "mobile", "telephone", "tel", "phone_number", "mobile_number", "contact_number", "mobile_phone"})


def _field_kind(key: str, parent: str) -> str | None:
    if key in _NAME_KEYS or key == "name" and parent in CALLER_PARENTS:
        return "name"
    if key in ("email", "e_mail") or key.startswith("email_") or key.endswith("_email"):
        return "email"
    if key in _PHONE_KEYS or key.endswith(("_phone", "_mobile")):
        return "phone"
    if key == "contact":
        return ""
    if key in ("postcode", "post_code", "postal_code", "zip", "zip_code"):
        return "postcode"
    if key in ("dob", "date_of_birth", "birth_date", "birthdate"):
        return "dob"
    if key in ("address", "home_address", "street") or re.fullmatch(r"address_line_?\d", key):
        return "address"
    return None


_LINE_KINDS = {"name": "name", "full name": "name", "customer": "name", "customer name": "name", "account holder": "name",
               "caller": "name", "email": "email", "e-mail": "email", "phone": "phone", "mobile": "phone", "telephone": "phone",
               "postcode": "postcode", "post code": "postcode", "address": "address", "date of birth": "dob", "dob": "dob"}
_LINE = re.compile(rf"(?im)^[ \t]*({'|'.join(sorted(map(re.escape, _LINE_KINDS), key=len, reverse=True))})[ \t]*[:\-][ \t]*(\S[^\n]{{1,79}}?)[ \t]*$")


def identity_fields(node, out: list | None = None, parent: str = "") -> list[tuple[str, str]]:
    """The (kind, value) pairs under identity keys of a tool result (a dict, a list, their JSON text, or "Name: ..." lines), at any
    depth. A card's, a merchant's or a payee's "name" is not the caller's."""
    out = [] if out is None else out
    if isinstance(node, str):
        try:
            node = json.loads(node)
        except ValueError:
            out += [(_LINE_KINDS[m[1].lower()], m[2]) for m in _LINE.finditer(node)]
            return out
    if isinstance(node, dict):
        for k, v in node.items():
            key = _key(k) if isinstance(k, str) else ""
            kind = _field_kind(key, parent)
            if kind is not None and isinstance(v, str):
                out.append((kind, v))
            elif kind == "phone" and isinstance(v, int) and not isinstance(v, bool):
                out.append(("phone", str(v)))
            elif kind == "name" and isinstance(v, dict):  # {"name": {"first": ..., "last": ...}}
                if parts := [x for x in v.values() if isinstance(x, str)]:
                    out.append(("name", " ".join(parts)))
            elif isinstance(v, dict | list) or isinstance(v, str) and v.lstrip()[:1] in ("{", "["):
                identity_fields(v, out, key or "-")
    elif isinstance(node, list):
        for v in node:
            identity_fields(v, out, parent or "-")  # a list at the top is many records, none of them the caller's by position
    return out
