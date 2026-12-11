"""Guardrail activation packs: fixed cases that prove each chosen control is really on. Deterministic: no model, no network."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from synapse.guard import floor, levels, topics
from synapse.guard.profile import ExtraMaskCheck, MaxSentencesCheck, effective
from synapse.studio.blocks.guardrail import GuardrailDef, to_profile, validate_guardrail

PACKS_DIR = Path(__file__).parent
FILES = ("screen", "masks", "sentences", "topics")
_SENTENCES = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class PackResult:
    passed: bool
    ran: int
    failures: tuple[str, ...]  # case ids
    uncovered: tuple[str, ...]  # "<control>:<id>" the profile sets beyond the floor with no pack case


def packs_sha(packs_dir: Path = PACKS_DIR) -> str:
    h = hashlib.sha256()
    for name in FILES:
        h.update(name.encode() + b"\0" + (packs_dir / f"{name}.json").read_bytes() + b"\0")
    return h.hexdigest()


PACKS_SHA256 = packs_sha()


def _cases(packs_dir: Path) -> list[dict]:
    return [c for name in FILES for c in json.loads((packs_dir / f"{name}.json").read_text())]


def _holds(case: dict, eff: floor.Profile) -> bool | None:
    """True or False for a case that applies to this profile, None when it does not apply."""
    kind = case["control"]
    if kind == "screen":
        if floor.SCREEN_ORDER.index(eff.screen) < floor.SCREEN_ORDER.index(case.get("min_screen", "standard")):
            return None
        return levels.screen_at(case["input"], eff.screen).flagged == case["expect"]["flag"]
    if kind == "extra_masks":
        if case["mask"] not in eff.extra_masks:
            return None
        out = ExtraMaskCheck(eff.extra_masks).push(case["input"])[0]
        return not any(v in out for v in case["absent"])
    if kind == "max_reply_sentences":
        if case["max"] != eff.max_reply_sentences:
            return None
        check = MaxSentencesCheck(eff.max_reply_sentences)
        released = [out for s in _SENTENCES.split(case["input"]) for out in check.push(s)] + check.finish()
        return len(released) <= eff.max_reply_sentences
    if kind == "blocked_topics":
        if case["topic"] not in eff.blocked_topics:
            return None
        return topics.hit(case["input"], [case["topic"]])
    raise ValueError(f"unknown pack control: {kind!r}")


def run_packs(g: GuardrailDef, *, packs_dir: Path = PACKS_DIR) -> PackResult:
    if validate_guardrail(g):
        return PackResult(False, 0, ("invalid_guardrail",), ())
    eff = effective(floor.FLOOR, to_profile(g))
    ran, failures, covered = 0, [], set()
    for case in _cases(packs_dir):
        verdict = _holds(case, eff)
        if verdict is None:
            continue
        ran += 1
        covered.add((case["control"], case.get("mask") or case.get("topic") or case.get("max")))
        if not verdict:
            failures.append(case["id"])
    uncovered = [f"extra_masks:{m}" for m in sorted(eff.extra_masks) if ("extra_masks", m) not in covered]
    uncovered += [f"blocked_topics:{t}" for t in sorted(eff.blocked_topics) if ("blocked_topics", t) not in covered]
    if eff.max_reply_sentences != floor.FLOOR_MAX_SENTENCES and ("max_reply_sentences", eff.max_reply_sentences) not in covered:
        uncovered.append(f"max_reply_sentences:{eff.max_reply_sentences}")
    return PackResult(not failures and not uncovered and ran > 0, ran, tuple(failures), tuple(uncovered))
