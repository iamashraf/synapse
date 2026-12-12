"""Builds the committed reference list scripts/wer_refs.json (fake data only, seeded). Run: python scripts/wer_refs.py"""
import json
import random
from pathlib import Path

import wer_score as ws

OUT = Path(__file__).with_name("wer_refs.json")
ORD_WORD = {c: o for o, c in ws.ORD.items()}  # cardinal -> ordinal word
CAPS = [m.capitalize() for m in ws.MONTHS]


def ordinal(n: int) -> str:
    if n in (10, 20, 30) or n < 20:
        return ORD_WORD[ws.n2w(n)]
    return ws.TENS[n // 10] + " " + ORD_WORD[ws.ONES[n % 10]]


def item(kind, say, ref, critical, trap=False):
    return {"kind": kind, "tier": "general" if kind == "sentence" else "critical", "say_text": say, "ref_words": ref,
            "critical": critical, "trap": trap}


def cards(rng):
    out = []
    for i in range(30):
        style = i % 5  # digits, pairs, oh, double, prefix+digits
        d = [rng.randrange(10) for _ in range(4)]
        if style == 2:
            d[rng.randrange(4)] = 0
        if style == 3:
            d[2] = d[1]
        if style == 1 and d[2:] == [0, 0] or style == 1 and d[:2] == [0, 0]:
            d[0] = 1
        words = [ws.ONES[x] for x in d]
        if style == 1:
            say = " ".join(" ".join(["oh", ws.ONES[p[1]]]) if p[0] == 0 else ws.n2w(p[0] * 10 + p[1]) for p in (d[:2], d[2:]))
        elif style == 3:
            say = f"{words[0]} double {words[1]} {words[3]}"
        else:
            say = " ".join(("oh" if x == 0 and style == 2 else w) for x, w in zip(d, words))
        ref = words
        if style == 4:
            say, ref = "card ending " + say, ["card", "ending"] + words
        trap = style != 1 and bool(set(d) & {2, 4, 8})
        out.append(item("card_last4", say, ref, list(range(len(ref) - 4, len(ref))), trap))
    return out


AMOUNTS = [  # say text, ref words, trap
    ("forty-two fifty", "forty two fifty", False), ("a hundred and five pounds", "one hundred and five", False),
    ("fifteen pounds", "fifteen", True), ("fifty pounds", "fifty", True), ("twelve pounds thirty", "twelve thirty", False),
    ("three hundred and twenty pounds", "three hundred and twenty", False), ("nine ninety nine", "nine ninety nine", False),
    ("fifteen fifty", "fifteen fifty", True), ("fifty fifteen", "fifty fifteen", True),
    ("eighteen pounds eighty", "eighteen eighty", True), ("eighty pounds eighteen", "eighty eighteen", True),
    ("two hundred and forty pounds", "two hundred and forty", False), ("seven pounds forty", "seven forty", False),
    ("sixty-five pounds", "sixty five", False), ("a hundred pounds", "one hundred", False),
    ("fourteen pounds forty", "fourteen forty", True), ("thirty pounds fifteen", "thirty fifteen", True),
    ("eight pounds twenty", "eight twenty", False), ("two pounds fifty", "two fifty", False),
    ("four hundred and fifteen pounds", "four hundred and fifteen", True)]


def amounts():
    return [item("amount", s, r.split(), list(range(len(r.split()))), t) for s, r, t in AMOUNTS]


def dobs(rng):
    out = []
    for _ in range(20):
        day, month, yy = rng.randrange(1, 29), rng.randrange(12), rng.randrange(50, 100)
        say = f"{ordinal(day)} of {CAPS[month]} nineteen {ws.n2w(yy)}"
        ref = (ws.n2w(day) + f" of {ws.MONTHS[month]} nineteen " + ws.n2w(yy)).split()
        out.append(item("dob", say, ref, [k for k, w in enumerate(ref) if w != "of"], yy == 50))
    return out


NAMES = ["Aoife Brennan", "Siobhan Keogh", "Tomasz Wierzbicki", "Priyanka Venkataraman", "Oluwaseun Adeyemi",
         "Zbigniew Kowalczyk", "Nguyen Thi Lan", "Caoimhe O'Rourke", "Hamish Drummond", "Yusuf Demirci", "Gwyneth Pryce",
         "Ishaan Chaudhry", "Mairead Gallagher", "Bartholomew Finch", "Ngozi Eze", "Lucasz Pilarski", "Thandiwe Mokoena",
         "Fergus Mac Alister", "Anneliese Vogt", "Dimitrios Papadakis"]


def names():
    out = []
    for k, n in enumerate(NAMES):
        say = f"my name is {n}" if k % 2 else n
        ref = ws.normalise(say)
        out.append(item("name", say, ref, list(range(len(ref) - len(ws.normalise(n)), len(ref)))))
    return out


YES_NO = [  # text, trap
    ("yes", 0), ("yeah", 0), ("no", 0), ("nope", 0), ("yep", 0), ("nah", 0), ("yes please", 0), ("no thanks", 0),
    ("yes that is right", 1), ("no that is wrong", 1), ("yes actually no", 1), ("no wait yes", 1),
    ("yes I would like to go ahead with the payment", 1), ("yes please send it to my phone", 1),
    ("no I do not want to continue", 1), ("yes that is my address", 1), ("I know that is correct", 1),
    ("no I know", 1), ("yes I know", 1), ("yeah go on then", 1), ("no that is not right", 1),
    ("yes I can confirm that", 1), ("sorry yes", 0), ("no sorry", 0), ("yes definitely", 0), ("no definitely not", 1),
    ("yes yes", 0), ("no no no", 0), ("I know it is mine", 1), ("yes of course", 1)]


def yes_nos():
    out = []
    for t, trap in YES_NO:
        ref = ws.normalise(t)
        out.append(item("yes_no", t, ref, [k for k, w in enumerate(ref) if w in ws.YES | ws.NO | {"know"}], bool(trap)))
    return out


def cancels():
    texts = ["cancel that", "stop", "never mind", "cancel", "cancel the payment", "stop that", "forget it", "abort",
             "no stop", "please stop", "scrap that", "cancel it", "never mind cancel that", "I want to cancel",
             "hold on stop"]
    return [item("cancel", t, ws.normalise(t), [k for k, w in enumerate(ws.normalise(t)) if w in ws.CANCEL]) for t in texts]


def sentences():
    texts = ["I lost my debit card", "I think someone has used my card", "my card was stolen on the train",
             "I want to report a missing card", "can you tell me my balance", "I need to block my card",
             "how do I change my address", "there is a payment I do not recognise", "I would like to order a new card",
             "I am calling about a direct debit", "what is the weather like today", "I forgot to set up my online banking",
             "can I speak to somebody about my account", "my card has been declined at the shop",
             "I would like to move some money to my savings"]
    return [item("sentence", t, ws.normalise(t), []) for t in texts]


def build() -> list[dict]:
    rng = random.Random(7)
    out = cards(rng) + amounts() + dobs(rng) + names() + yes_nos() + cancels() + sentences()
    seen: dict = {}
    for it in out:
        seen[it["kind"]] = seen.get(it["kind"], 0) + 1
        it["id"] = f"{it['kind']}-{seen[it['kind']]:02d}"
    return [{k: it[k] for k in ("id", "tier", "kind", "say_text", "ref_words", "critical", "trap")} for it in out]


if __name__ == "__main__":
    items = build()
    OUT.write_text(json.dumps(items, indent=1) + "\n")
    print(f"wrote {len(items)} items to {OUT}")
