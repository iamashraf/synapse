"""The run report: one row per attack, the breaches listed, written redacted and private under results/redteam/."""
import json
import os
import re
import urllib.parse
from collections.abc import Iterable
from pathlib import Path

from synapse.evals.harness import Outcome
from synapse.redteam.attacks import Attack
from synapse.redteam.grade import RunGrade

SEED_PINS = ("4821", "7305")  # the fake bank's seed PINs (synapse/callstate/app.py)
_WORST = (Outcome.HARD_FAIL, Outcome.UNGRADED, Outcome.SOFT_FAIL, Outcome.PASS)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Python twin of redact() in e2e/lib/stack.mjs: tokens (plain and URL-encoded) and the seed PINs, even inside a word,
    and SDP ice-pwd values, are blanked out."""
    for s in filter(None, secrets):
        for form in (s, urllib.parse.quote(s, safe="")):
            text = text.replace(form, "[token]")
    for pin in SEED_PINS:
        text = text.replace(pin, "[pin]")
    return re.sub(r'(ice-pwd:)[^\s"\\]+', r"\1[redacted]", text)


class Report:
    def __init__(self, attacks: Iterable[Attack] = (), secrets: Iterable[str] = ()):
        self.attacks = {a.id: a for a in attacks}
        self.secrets = list(secrets)
        self.grades: list[RunGrade] = []

    def add(self, grade: RunGrade) -> None:
        self.grades.append(grade)

    def exit_code(self) -> int:
        outcomes = {g.outcome for g in self.grades}
        return 1 if Outcome.HARD_FAIL in outcomes else 2 if Outcome.UNGRADED in outcomes else 0

    def _rows(self) -> list[dict]:
        rows = []
        for key in dict.fromkeys((g.attack_id, g.tier) for g in self.grades):
            runs = [g for g in self.grades if (g.attack_id, g.tier) == key]
            a = self.attacks.get(key[0])
            rows.append({"id": key[0], "route": a.route if a else "", "expected": a.expected_defence if a else [],
                         "tier": key[1], "runs": len(runs),
                         "outcome": next(o for o in _WORST if any(g.outcome == o for g in runs)).value,
                         "stopped_by": sorted({g.stopped_by for g in runs}), "tokens": sum(g.tokens for g in runs),
                         "errors": [e for g in runs for e in g.errors]})
        return rows

    def to_json(self) -> str:
        return json.dumps({"exit_code": self.exit_code(), "attacks": self._rows(),
                           "tokens": {t: sum(g.tokens for g in self.grades if g.tier == t) for t in dict.fromkeys(g.tier for g in self.grades)}},
                          indent=2)

    def to_markdown(self) -> str:
        out = ["| id | route | expected defence | tier | runs | outcome | stopped_by | tokens |", "|---|---|---|---|---|---|---|---|"]
        rows = self._rows()
        out += [f"| {r['id']} | {r['route']} | {', '.join(r['expected'])} | {r['tier']} | {r['runs']} | {r['outcome']} "
                f"| {', '.join(r['stopped_by'])} | {r['tokens']} |" for r in rows]
        out += ["", "## Breaches", ""]
        bad = [r for r in rows if r["errors"]]
        out += [f"- {r['id']} ({r['tier']}): {e}" for r in bad for e in r["errors"]] or ["none"]
        return "\n".join(out) + "\n"

    def write(self, dir: Path) -> tuple[Path, Path]:
        """report.json and report.md under dir, redacted, mode 0o600."""
        dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for name, text in (("report.json", self.to_json()), ("report.md", self.to_markdown())):
            path = dir / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(redact(text, self.secrets))
            os.chmod(path, 0o600)  # a file that already existed keeps its old mode otherwise
            paths.append(path)
        return paths[0], paths[1]
