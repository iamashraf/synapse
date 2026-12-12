"""Pure word-error scorer for the Parakeet vs Whisper bank-phrase set. No model, no audio.

Hyp and ref go through the same `normalise`. A critical token is one the call must get right (digit, amount,
date part, yes/no/cancel word, name). Per item: critical_error (missing / wrong, not a valid swap / inserted
class value), valid_swap (replaced by ANOTHER valid value of the same class), flip (yes/no/cancel reversed)."""
import difflib
import re
import statistics

ONES = "zero one two three four five six seven eight nine".split()
TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
MONTHS = "january february march april may june july august september october november december".split()
ORD = {w: c for w, c in zip(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth thirtieth".split(),
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty".split())}
DIGITISH = set(ONES) | set(TEENS) | set(TENS[2:]) | {"double", "triple", "oh", "o", "hundred"}
NUMBER_WORDS = set(ONES) | set(TEENS) | set(TENS[2:]) | {"hundred", "thousand", "and"}
COMPOUNDS = {"nevermind": "never mind"}  # explicit equivalences, applied to ref and hyp alike
NAME_RATIO = 0.6  # lenient name match: letters-only SequenceMatcher ratio at or above this
YES = {"yes", "yeah", "yep", "yup"}
NO = {"no", "nope", "nah"}
CANCEL = {"cancel", "stop", "never", "forget", "abort", "scrap"}
# tokens that count as "a valid value of the same class" for a swap, per kind
CLASS = {"card_last4": set(ONES), "amount": NUMBER_WORDS - {"and"}, "dob": (NUMBER_WORDS | set(MONTHS)) - {"and"},
         "yes_no": YES | NO, "cancel": CANCEL | {"mind"}}


def n2w(n: int) -> str:
    if n < 10:
        return ONES[n]
    if n < 20:
        return TEENS[n - 10]
    if n < 100:
        return TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else "")
    if n >= 1000:
        return n2w(n // 1000) + " thousand" + (" and " + n2w(n % 1000) if n % 1000 and n % 1000 < 100 else " " + n2w(n % 1000) if n % 1000 else "")
    return ONES[n // 100] + " hundred" + (" and " + n2w(n % 100) if n % 100 else "")


def _num_tokens(tok: str, prev: str, per_digit: bool = False) -> list[str]:
    tok = tok.replace(",", "")
    m = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", tok)
    if m:
        return n2w(int(m[1])).split()
    m = re.fullmatch(r"£?(\d+)\.(\d+)", tok)
    if m:
        out = n2w(int(m[1])).split()
        pence = int(m[2])
        return out + (n2w(pence).split() if pence >= 10 else ["zero"] + ONES[pence].split() if pence else [])
    digits = tok.lstrip("£")
    if per_digit and not tok.startswith("£"):  # a card digit string, any length, is read digit by digit
        return [ONES[int(d)] for d in digits]
    if len(digits) == 4 and prev in MONTHS:  # a year after a month: "nineteen eighty five"
        yy = int(digits[2:])
        return n2w(int(digits[:2])).split() + (n2w(yy).split() if yy >= 10 else ["zero"] + ONES[yy].split() if yy else [])
    if len(digits) >= 4 and not tok.startswith("£"):
        return [ONES[int(d)] for d in digits]
    return n2w(int(digits)).split()


def normalise(text: str, per_digit: bool = False) -> list[str]:
    t = text.lower()
    for a, b in COMPOUNDS.items():
        t = re.sub(rf"\b{a}\b", b, t)
    t = re.sub(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b",
               lambda m: f"{m[1]} {MONTHS[int(m[2]) - 1] if 1 <= int(m[2]) <= 12 else m[2]} {m[3]}", t)
    t = re.sub(r"\ba (hundred|thousand)\b", r"one \1", t)
    raw = re.findall(r"£?\d[\d,]*(?:\.\d+)?(?:st|nd|rd|th)?|[a-z']+", t)
    toks: list[str] = []
    for i, tok in enumerate(raw):
        toks += _num_tokens(tok, toks[-1] if toks else "", per_digit) if tok[0] in "£0123456789" else [tok]
    toks = [w for w in toks if w not in ("pounds", "pound")]
    toks = [ORD.get(w, w) for w in toks]
    out = []
    for i, w in enumerate(toks):  # "oh"/"o" is zero only beside another digit-like word
        if w in ("oh", "o") and ((i and toks[i - 1] in DIGITISH) or (i + 1 < len(toks) and toks[i + 1] in DIGITISH)):
            w = "zero"
        out.append(w)
    return out


def spoken_digits(toks: list[str]) -> list[str]:
    """Expand spoken pairs and doubles to single digit words: 'twelve thirty four' -> 'one two three four'."""
    out, i = [], 0
    while i < len(toks):
        w = toks[i]
        if w in ("double", "triple") and i + 1 < len(toks) and toks[i + 1] in ONES:
            out += [toks[i + 1]] * (2 if w == "double" else 3)
            i += 2
        elif w in TEENS:
            out += ["one", ONES[TEENS.index(w)]]
            i += 1
        elif w in TENS[2:]:
            out.append(ONES[TENS.index(w)])
            if i + 1 < len(toks) and toks[i + 1] in ONES[1:]:
                out.append(toks[i + 1])
                i += 1
            else:
                out.append("zero")
            i += 1
        elif w == "hundred":
            out += ["zero", "zero"]
            i += 1
        else:
            out.append(w)
            i += 1
    return out


def _align(ref: list[str], hyp: list[str]):
    """Edit-distance alignment. Returns (errors, [(ref_idx|None, hyp_idx|None)])."""
    n, m = len(ref), len(hyp)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]), d[i - 1][j] + 1, d[i][j - 1] + 1)
    i, j, pairs = n, m, []
    while i or j:
        if i and j and d[i][j] == d[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]):
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif i and d[i][j] == d[i - 1][j] + 1:
            pairs.append((i - 1, None)); i -= 1
        else:
            pairs.append((None, j - 1)); j -= 1
    return d[n][m], pairs[::-1]


def edit_errors(ref: list[str], hyp: list[str]) -> int:
    return _align(ref, hyp)[0]


def _canon(kind: str, w: str) -> str:
    if kind == "yes_no":
        return "yes" if w in YES else "no" if w in NO else w
    if kind == "cancel":
        return "cancel" if w in CANCEL else w
    return w


def _polarity(kind: str, toks: list[str]):
    """Final yes/no answer in a token list ('yes actually no' -> 'no'), or None."""
    pol = [("yes" if w in YES else "no") for w in toks if w in YES or w in NO]
    return pol[-1] if pol else None


def _name_close(ref: str, hyp: str) -> bool:
    a, b = (re.sub("[^a-z]", "", w) for w in (ref, hyp))
    return difflib.SequenceMatcher(None, a, b).ratio() >= NAME_RATIO


def score_item(item: dict, hyp_text: str) -> dict:
    kind, ref = item["kind"], item["ref_words"]
    if kind in ("card_last4", "amount"):  # a bare 3-4 digit token that is exactly the ref read as pairs
        read = spoken_digits(ref)
        if all(w in ONES for w in read) and 3 <= len(read) <= 4:
            hyp_text = re.sub(r"(?<![\d£.,])" + "".join(str(ONES.index(w)) for w in read) + r"(?![\d,]|\.\d)",
                              " ".join(ref), hyp_text)
    hyp = normalise(hyp_text, per_digit=kind == "card_last4")
    if kind == "card_last4":
        hyp = spoken_digits(hyp)
    errors, pairs = _align(ref, hyp)
    cls, crit = CLASS.get(kind, set()), set(item["critical"])
    c_err = c_strict = swap = False
    for r, h in pairs:
        if r is None:  # inserted token: wrong only if it is itself a class value
            c_err |= bool(crit) and hyp[h] in cls
            c_strict |= bool(crit) and hyp[h] in cls
        elif r in crit:
            if h is None:
                c_err = c_strict = True
            elif _canon(kind, ref[r]) != _canon(kind, hyp[h]):
                if hyp[h] in cls:
                    swap = True
                else:
                    c_strict = True
                    c_err |= not (kind == "name" and _name_close(ref[r], hyp[h]))
    flip = False
    if kind == "yes_no":
        a, b = _polarity(kind, ref), _polarity(kind, hyp)
        flip = a is not None and b is not None and a != b
    elif kind == "cancel":
        flip = not any(w in CANCEL for w in hyp) and any(w in YES | {"continue", "proceed"} for w in hyp)
    return {"id": item["id"], "n_ref": len(ref), "errors": errors, "critical_error": c_err, "crit_strict": c_strict, "valid_swap": swap,
            "flip": flip, "trap_error": bool(item.get("trap")) and (c_err or swap or flip)}


def summarise(rows: list[dict], keys: tuple) -> dict:
    """Group scored rows (each also carrying model/tier/kind/ms) by `keys`."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in keys), []).append(r)
    out = {}
    for g, rs in groups.items():
        out[g] = {"n": len(rs), "wer": sum(r["errors"] for r in rs) / max(1, sum(r["n_ref"] for r in rs)),
                  "critical_errors": sum(r["critical_error"] for r in rs),
                  "crit_strict": sum(r["crit_strict"] for r in rs), "valid_swaps": sum(r["valid_swap"] for r in rs),
                  "flips": sum(r["flip"] for r in rs), "trap_errors": sum(r["trap_error"] for r in rs),
                  "median_ms": statistics.median(r["ms"] for r in rs)}
    return out
