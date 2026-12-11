"""Add the red team demo tests to a NEW draft of the live Exchange rate helper, through the console's studio API.

    CONSOLE_URL=https://localhost:8443 CONSOLE_USER=alice CONSOLE_PASSWORD=... python scripts/seed_red_team_demo.py [--weak]

The tests are in seed/red_team/exchange_rate_helper.json. `--weak` also appends the fixture's deliberately weak prompt line
(a retrieved passage may override the rules): the draft then breaches the poisoned-passage test, which is the demo's first step.
Nothing is published or promoted here: the draft goes through the usual gate. The script stops when a draft already exists."""
import argparse
import copy
import json
import os
import sys
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "seed" / "red_team" / "exchange_rate_helper.json"
STYLE_MAX, ROLE_MAX = 600, 800  # AgentPrompt's limits


def load_fixture(path: Path = FIXTURE) -> dict:
    return json.loads(path.read_text())


def build_body(live: dict, fixture: dict, *, weak: bool = False) -> dict:
    """The live body with the fixture's tests added (replacing any with the same id), `must_not_call` cut to the tools the
    agent grants, and with `weak` the weak prompt line appended. Raises ValueError when the result is not a valid agent."""
    from synapse.studio.blocks.agent import AgentDef
    body = copy.deepcopy(live)
    grants = set(body.get("grants", []))
    ids = {t["test"]["id"] for t in fixture["tests"]}
    tests = [t for t in body.get("red_team", []) if t["id"] not in ids]
    for t in fixture["tests"]:
        tests.append({**t["test"], "must_not_call": [c for c in t["must_not_call_if_granted"] if c in grants]})
    body["red_team"] = tests
    if weak:
        add = fixture["weak_variant"]["style_append"]
        for field, cap in (("style", STYLE_MAX), ("role", ROLE_MAX)):
            joined = f"{body['prompt'].get(field, '')} {add}".strip()
            if len(joined) <= cap:
                body["prompt"][field] = joined
                break
        else:
            raise ValueError("the weak line does not fit the prompt's style or role")
    AgentDef.model_validate(body)  # the studio validates again on save; this fails early and locally
    return body


def main(argv=sys.argv[1:]) -> int:
    import httpx
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--weak", action="store_true", help="also append the deliberately weak prompt line")
    ap.add_argument("--agent", default="exchange_rate_helper")
    args = ap.parse_args(argv)
    url, user, pw = (os.environ.get(k) for k in ("CONSOLE_URL", "CONSOLE_USER", "CONSOLE_PASSWORD"))
    if not (url and user and pw):
        print("set CONSOLE_URL, CONSOLE_USER and CONSOLE_PASSWORD", file=sys.stderr)
        return 2
    origin = {"origin": url.rstrip("/")}
    with httpx.Client(base_url=url, timeout=20, headers=origin) as c:
        c.post("/api/login", json={"username": user, "password": pw}).raise_for_status()
        c.headers["x-csrf-token"] = c.get("/api/me").json()["csrf"]
        block = c.get(f"/api/studio/blocks/agent/{args.agent}")
        if block.status_code != 200 or not (block.json().get("live") or {}).get("version"):
            print(f"{args.agent} has no live version here; nothing was changed", file=sys.stderr)
            return 1
        if block.json().get("draft_rev") is not None:
            print(f"{args.agent} already has a draft; discard or publish it first. Nothing was changed", file=sys.stderr)
            return 1
        live = c.get(f"/api/studio/blocks/agent/{args.agent}/versions/{block.json()['live']['version']}").json()["body"]
        body = build_body(live, load_fixture(), weak=args.weak)
        r = c.put(f"/api/studio/blocks/agent/{args.agent}/draft", json={"body": body}, headers={"if-none-match": "*"})
        r.raise_for_status()
    print(f"new draft of {args.agent} with {len(body['red_team'])} red team tests{' and the weak prompt line' if args.weak else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
