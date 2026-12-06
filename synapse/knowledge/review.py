"""Reviewer CLI, run inside the knowledge container: `python -m synapse.knowledge.review list|show|mark|export`.

Prints JSON. An unknown answer id prints a message on stderr and exits 1. The staff endpoint POST /answers/{id}/review uses the same AnswerLog."""
import argparse
import json
import os
import sys
from pathlib import Path

from synapse.knowledge.answerlog import AnswerLog


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m synapse.knowledge.review")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--call")
    ls.add_argument("--unreviewed", action="store_true")
    sub.add_parser("show").add_argument("id")
    mark = sub.add_parser("mark")
    mark.add_argument("id")
    mark.add_argument("verdict", choices=["correct", "incorrect"])
    mark.add_argument("--reviewer", required=True)
    mark.add_argument("--note", default="")
    ex = sub.add_parser("export")
    ex.add_argument("--out", required=True)
    ex.add_argument("--heldout", required=True)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log = AnswerLog(Path(os.environ.get("KNOWLEDGE_DB", "results/knowledge/answers.db")))
    try:
        if args.cmd == "list":
            out = log.list(call_id=args.call, unreviewed=args.unreviewed)
        elif args.cmd == "show":
            out = log.get(args.id)
            if out is None:
                raise KeyError(args.id)
        elif args.cmd == "mark":
            log.review(args.id, args.verdict, args.reviewer, args.note)
            out = {"marked": args.id, "verdict": args.verdict}
        else:
            heldout = [json.loads(line)["question"] for line in Path(args.heldout).read_text(encoding="utf-8").splitlines() if line.strip()]
            out = {"exported": log.export_reviewed(Path(args.out), heldout)}
    except KeyError as e:
        print(f"unknown answer id: {e.args[0]}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
