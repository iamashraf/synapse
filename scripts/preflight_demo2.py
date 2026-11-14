"""Demo-2 preflight, offline half: for each of the 5 cases in notes/sdd/tracks/demo-2.md, does a flow exist, load,
pass the gate's static checks and carry the tools and handoffs that case needs? No stack, no model, no request.

Run: .venv/bin/python scripts/preflight_demo2.py [--strict]   Prints PASS / NOT YET / FAIL per check; exits 1 only on a FAIL (with --strict, on a NOT YET too).
NOT YET means 1a's flow for that case is not on this branch. Tool names, flow folders and the handoff event are 1a's; person_line does not exist yet."""
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # run as a script
from scripts.preflight import Report  # noqa: E402
from synapse.flow import store  # noqa: E402
from synapse.flow.catalogue import DEFAULT  # noqa: E402
from synapse.flow.loader import FlowFormatError, load_file  # noqa: E402
from synapse.flow.validate import validate  # noqa: E402

OWNER = "flow-engine synapse-1a"
VERIFY = "check_verification"


@dataclass(frozen=True)
class Case:
    name: str
    flow: str  # provisional: the flow folder under flows/
    needs: tuple[str, ...] = ()  # tool names some agent step must grant
    forbids: tuple[str, ...] = ()  # tool names no step may grant (no verification for a product question)
    read_only: bool = False  # no state-changing tool anywhere in the flow
    handoff_event: str | None = None  # an edge event some step must have


CASES = (
    # the lost-card case runs on the active main line (main_line v003), not the older lost_card_line folder
    Case("lost or stolen card", "main_line", needs=(VERIFY, "request_freeze", "order_replacement_card")),
    # open_dispute is off the demo path: the account case is check_balance and list_transactions, both read-only
    Case("account question", "account_line", needs=(VERIFY, "verify_caller", "check_balance", "list_transactions"), read_only=True),
    Case("product question from the knowledge base", "product_line", needs=("search_knowledge",), forbids=(VERIFY,), read_only=True),
    Case("ask for a person", "person_line", handoff_event="handoff_human"),  # flow not written yet: NOT YET
    Case("chat that switches to a call", "chat_to_call_line"),  # the switch is call-state room metadata, not a flow edge
)


def latest(flow: str, root: Path) -> Path | None:
    versions = sorted((root / flow).glob("v*.yaml"), key=lambda f: int(re.sub(r"\D", "", f.stem) or 0))  # v10 after v2
    return versions[-1] if versions else None


def check_case(case: Case, report: Report, root: Path = store.FLOWS_ROOT) -> None:
    path = latest(case.flow, root)
    if path is None:
        report.add(f"{case.name}: flow {case.flow}", "NOT YET", f"owner {OWNER}")
        return
    try:
        doc, _ = load_file(path)
    except FlowFormatError as e:
        report.add(f"{case.name}: {path.name} loads", "FAIL", str(e)[:120])
        return
    issues = validate(doc).issues
    report.add(f"{case.name}: {path.name} passes the static gate", "FAIL" if issues else "PASS",
               "; ".join(f"{i.code} {i.step or ''}" for i in issues[:3]))
    granted = {t for s in doc.steps.values() if s.type == "agent" for t in s.tools}
    events = {e for s in doc.steps.values() for e in getattr(s, "on", {})}
    for tool in case.needs:
        if DEFAULT.tool(tool) is None:  # not in the catalogue yet: the tool is unbuilt, not the flow wrong
            report.add(f"{case.name}: grants {tool}", "NOT YET", f"tool not in the catalogue, owner {OWNER}")
        else:
            report.add(f"{case.name}: grants {tool}", "PASS" if tool in granted else "FAIL")
    for tool in case.forbids:
        report.add(f"{case.name}: does not grant {tool}", "FAIL" if tool in granted else "PASS")
    if case.read_only:
        changing = sorted(t for t in granted if (c := DEFAULT.tool(t)) and c.state_changing)
        report.add(f"{case.name}: read-only", "FAIL" if changing else "PASS", ", ".join(changing))
    if case.handoff_event:
        report.add(f"{case.name}: has a {case.handoff_event} edge", "PASS" if case.handoff_event in events else "FAIL")


def main(argv=None, root: Path = store.FLOWS_ROOT) -> int:
    strict = "--strict" in (argv if argv is not None else sys.argv[1:])
    report = Report()
    for case in CASES:
        check_case(case, report, root)
    print(report.summary())
    n = {v: sum(r[1] == v for r in report.rows) for v in ("PASS", "NOT YET", "FAIL")}
    print(f"{n['PASS']} PASS (flow loads and passes the static gate; not checked: published/bound), "
          f"{n['NOT YET']} NOT YET, {n['FAIL']} FAIL" + ("" if n["NOT YET"] == 0 else "  (not demo-ready until NOT YET is 0)"))
    return report.exit_code() or int(strict and n["NOT YET"] > 0)


if __name__ == "__main__":
    sys.exit(main())
