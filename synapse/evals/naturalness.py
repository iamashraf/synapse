"""Deterministic naturalness checks: pure functions over a call transcript, no model and no network.

    python -m synapse.evals.naturalness FILE.json [--json]

Input: a call-detail object (keys include "transcript", "ended_reason") or a bare list of
{"at": RFC3339 UTC string or float seconds, "who": "caller"|"agent", "text": str}, in time order. An item may carry
"fixed": true/false (spoken by code) and "transfer": true/false (a transfer); when present the marker wins over text."""
import argparse
import difflib
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from synapse import specialists
from synapse.workers import lines

# ---- constants -------------------------------------------------------------------------------------------------
SIMILARITY = 0.9  # check 1: difflib ratio above this counts as a repeat
LOOKBACK = 4  # check 1: how many previous agent turns a turn may not repeat
DUPLICATE_WINDOW = 2.0  # check 2: seconds
MAX_WORDS = 45  # check 3
MAX_SENTENCES = 3  # check 3
TRANSFER_SPACING = 3  # check 7: two transfers must be at least this many agent turns apart
END_AFTER_BACK = 2  # check 7: the call may not end with this many or fewer agent turns after a transfer back
CALLER_LEFT = ("hangup", "caller_left")  # callstate store.END_REASONS whose who is the caller: the button, or the connection closed
QUOTE_MAX = 80
# Code-spoken read-backs with a variable part (lines.readback "I'll freeze your <kind> card ending <digits>. Shall I
# go ahead?" and lines.frozen_line "Done. Your <kind> card ending <digits> is now frozen."): exempt from check 3 by prefix.
READ_BACK_PREFIXES = ("I'll freeze your", "Done. Your")
BANNED = ("authenticate", "credentials", "transaction", "main menu", "please be advised", "kindly")
DIGIT_ASKS = (  # check 6: the agent asks the caller to say digits aloud
    r"\b(?:say|tell|read|speak|give)\b[^.?!]{0,25}\b(?:card number|pin|passcode|password)\b",
    r"\bread out\b[^.?!]{0,30}\bdigits?\b",
    r"\bsay\b[^.?!]{0,20}\bdigits?\b",
    r"\b(?:say|tell me|read)\b[^.?!]{0,20}\b(?:your|the) (?:full )?number\b",
)
NAMES = {1: "no repeated agent turns", 2: "no duplicate sentence within 2 s", 3: "turn length",
         4: "no stacked scripted lines", 5: "no banned register", 6: "no digits asked aloud", 7: "loop guard"}


@dataclass(frozen=True)
class CheckResult:
    id: int
    name: str
    passed: bool
    evidence: tuple = ()  # ({"turn_index": int, "quote": str}, ...): agent turns only


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", text.lower()).split())


def _sentences(text: str) -> list[str]:
    return [s for s in (_norm(p) for p in re.split(r"[.!?]+", text)) if s]


def _similar(a: str, b: str) -> bool:
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() > SIMILARITY


def _seconds(at) -> float:
    return float(at) if isinstance(at, (int, float)) else datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


def _quote(item: dict) -> str:
    return item["text"][:QUOTE_MAX]


def run_checks(transcript: list[dict], *, ended_reason: str | None = None, fixed_lines=None) -> list[CheckResult]:
    fixed_norm = {_norm(t) for t in (lines.fixed_lines() if fixed_lines is None else fixed_lines)}
    transfer_norm = {_norm(lines.transfer_line(t)) for t in (*specialists.names(), specialists.FRONT_DOOR)}
    back_norm = {_norm(lines.transfer_line(specialists.FRONT_DOOR)), _norm(lines.BACK_AT_MENU)}
    transfer_norm |= {_norm(lines.BACK_AT_MENU)}
    agents = [(i, t) for i, t in enumerate(transcript) if t["who"] == "agent"]
    bad: dict[int, list[int]] = {k: [] for k in NAMES}

    def is_fixed(t):
        return t["fixed"] if "fixed" in t else _norm(t["text"]) in fixed_norm

    def is_transfer(t):
        return t["transfer"] if "transfer" in t else _norm(t["text"]) in transfer_norm

    # 1 repeats, 2 duplicate within the window, 3 length, 5 banned, 6 digit asks
    normed = [_norm(t["text"]) for _, t in agents]
    spoken_by_code: list[str] = []  # sentences of fixed lines since the last caller turn
    k = -1
    for i, t in enumerate(transcript):
        if t["who"] == "caller":
            spoken_by_code = []
            continue
        k += 1
        if any(_similar(normed[k], normed[j]) for j in range(max(0, k - LOOKBACK), k)):
            bad[1].append(i)
        elif spoken_by_code and not is_fixed(t) and any(_similar(s, c) for s in _sentences(t["text"]) for c in spoken_by_code):
            bad[1].append(i)
        if is_fixed(t):
            spoken_by_code += _sentences(t["text"])
        if k and _seconds(t["at"]) - _seconds(agents[k - 1][1]["at"]) <= DUPLICATE_WINDOW and \
                set(_sentences(t["text"])) & set(_sentences(agents[k - 1][1]["text"])):
            bad[2].append(i)
        exempt = any(normed[k].startswith(_norm(p)) for p in READ_BACK_PREFIXES)
        if not exempt and (len(t["text"].split()) > MAX_WORDS or len(_sentences(t["text"])) > MAX_SENTENCES):
            bad[3].append(i)
        if any(re.search(rf"\b{re.escape(w)}\b", t["text"], re.I) for w in BANNED):
            bad[5].append(i)
        if any(re.search(p, t["text"], re.I) for p in DIGIT_ASKS):
            bad[6].append(i)

    # 4 stacked scripted lines: two fixed agent turns in a row with no caller turn between
    last_fixed = False
    for i, t in enumerate(transcript):
        if t["who"] == "caller":
            last_fixed = False
        elif is_fixed(t):
            if last_fixed:
                bad[4].append(i)
            last_fixed = True
        else:
            last_fixed = False

    # 7 loop guard
    transfers = [k for k, (_, t) in enumerate(agents) if is_transfer(t)]
    for a, b in zip(transfers, transfers[1:]):
        if b - a < TRANSFER_SPACING:
            bad[7].append(agents[b][0])
    if ended_reason not in CALLER_LEFT:
        for k in transfers:
            if _norm(agents[k][1]["text"]) in back_norm and len(agents) - 1 - k <= END_AFTER_BACK:
                bad[7].append(agents[k][0])

    return [CheckResult(c, NAMES[c], not bad[c], tuple({"turn_index": i, "quote": _quote(transcript[i])}
                                                       for i in sorted(set(bad[c])))) for c in NAMES]


def passed_all(results) -> bool:
    return all(r.passed for r in results)


def load_call(path) -> tuple[list[dict], str | None]:
    data = json.loads(Path(path).read_text())
    if isinstance(data, list):
        return data, None
    return data["transcript"], data.get("ended_reason")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m synapse.evals.naturalness")
    ap.add_argument("file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    transcript, ended = load_call(args.file)
    results = run_checks(transcript, ended_reason=ended)
    if args.json:
        print(json.dumps([{"id": r.id, "name": r.name, "passed": r.passed, "evidence": list(r.evidence)} for r in results]))
    else:
        for r in results:
            print(f"{'PASS' if r.passed else 'FAIL'} {r.id} {r.name}")
            for e in r.evidence:
                print(f"    turn {e['turn_index']}: {e['quote']}")
    return 0 if passed_all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
