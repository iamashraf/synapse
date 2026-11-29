"""Who must sign a change, and whether the signature rows meet that rule. Pure: no store, no clock, no environment.

The release policy (owner 2026-11-29, ADR 0156) is mode `second_person`: a low-risk (R0) change goes live with one admin and
a step-up; a high-risk (R1) change also needs one approval by a person who is none of its authors. Nothing here knows the
studio: any versioned object (a prompt release, a flow publish) can judge its rows with `required_signers` and `satisfied`."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from synapse.studio.lifecycle import Risk

Channel = Literal["browser", "shell"]
Need = tuple[Channel, Literal["author", "other", "owner", "any"]]
APPROVAL_MODE_KEY = "STUDIO_APPROVAL_MODE"
MODES = ("second_person", "auto", "single_signer", "two_person")


@dataclass(frozen=True)
class ApprovalRow:
    approver: str
    channel: Channel
    decision: Literal["approve", "reject"]
    at: float
    stepup_at: float | None
    version_sha: str
    gate_sha: str | None


@dataclass(frozen=True)
class Rule:
    needs: tuple[Need, ...]  # all must hold, each met by a different approver
    blocked: tuple[str, ...] = ()  # a rule that can never be met: the codes to report


@dataclass(frozen=True)
class Requirement:
    ok: bool
    missing: tuple[str, ...]  # fixed codes: fresh_stepup, second_approver, shell_cosign, second_signature, hash_mismatch, self_approval, rejected


def mode_from_env(env: Mapping[str, str]) -> str:
    """second_person when unset or empty; an unknown value raises, so a typo never loosens the rule."""
    mode = env.get(APPROVAL_MODE_KEY) or "second_person"
    if mode not in MODES:
        raise ValueError(f"{APPROVAL_MODE_KEY} must be one of {', '.join(MODES)}")
    return mode


def required_signers(risk: Risk, author: str, pool: frozenset[str], mode: str) -> Rule:
    if mode not in MODES:
        raise ValueError(f"unknown approval mode {mode!r}")
    if mode == "second_person":  # no pool needed: "other" is checked against the version's authors
        return Rule(()) if risk == "R0" else Rule((("browser", "other"),))
    if risk == "R0":
        return Rule((("browser", "any"),))
    others = pool - {author}
    if mode == "two_person":
        if len(others) < 2:
            return Rule((), ("second_approver",))
        return Rule((("browser", "other"), ("browser", "other")))
    if mode == "auto" and others:
        return Rule((("browser", "other"),))
    return Rule((("browser", "author"), ("shell", "owner")))


def satisfied(rule: Rule, rows: Sequence[ApprovalRow], *, author: str, owner_os_user: str | None, version_sha: str,
              gate_sha: str | None, now: float, stepup_max_age: float = 300.0,
              authors: frozenset[str] = frozenset()) -> Requirement:
    authors = authors | {author}  # every editor of the draft, not only the submitter
    if rule.blocked:
        return Requirement(False, rule.blocked)
    mine = [r for r in rows if r.version_sha == version_sha and r.gate_sha == gate_sha]
    if any(r.decision == "reject" for r in mine):
        return Requirement(False, ("rejected",))
    approves = [r for r in mine if r.decision == "approve"]

    def fresh(r: ApprovalRow) -> bool:  # judged when the approval was given: it holds while the version and gate shas do
        return r.channel == "shell" or (r.stepup_at is not None and 0 <= r.at - r.stepup_at <= stepup_max_age and r.at <= now)

    def fits(who: str, r: ApprovalRow) -> bool:
        return {"author": r.approver == author, "other": r.approver not in authors, "any": True,
                "owner": owner_os_user is not None and r.approver == owner_os_user}[who]

    used: set[str] = set()
    missing: list[str] = []
    others = 0
    for channel, who in rule.needs:
        others += who == "other"
        cands = [r for r in approves if r.channel == channel and r.approver not in used and fits(who, r)]
        good = [r for r in cands if fresh(r)]
        if good:
            used.add(good[0].approver)
        elif cands:
            missing.append("fresh_stepup")
        elif who == "other" and any(r.approver in authors and r.channel == "browser" for r in approves):
            missing.append("self_approval")
        else:
            missing.append({"owner": "shell_cosign", "other": "second_approver" if others == 1 else "second_signature"}
                           .get(who, "fresh_stepup"))
    if missing and len(approves) < len([r for r in rows if r.decision == "approve"]):
        missing.append("hash_mismatch")
    return Requirement(not missing, tuple(dict.fromkeys(missing)))
