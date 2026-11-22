"""Exact token counts of each Claude call site's static prefix (tools + system), via the FREE messages.count_tokens
endpoint only. Never calls messages.create. Sends only repo prompt text and tool schemas plus one user message "x";
no caller data. Auth is the repo's own: make_sdk(role) (the host `ant` login, no key read or printed).

  .venv/bin/python scripts/cache_count_tokens.py [--out counts.json]     # about 15 count_tokens calls
"""
import argparse
import json

from synapse.control.observers import OBSERVERS
from synapse.evals.harness import tool_schemas
from synapse.evals.judge import ClaimVerdicts, Claims, Verdict
from synapse.prompts.registry import system_prompt
from synapse.providers.factory import make_sdk
from synapse.specialists import FRONT_DOOR, names
from synapse.studio.assistant.__main__ import _prompt as studio_prompt
from synapse.studio.assistant.quoting import system_preamble

MIN_TOKENS = 512  # haiku-5-5 and sonnet-5-5, docs build-with-claude/prompt-caching, 2026-11-22


def _judge_tool(name: str, model) -> dict:
    return {"name": name, "description": "Record your answer.", "input_schema": model.model_json_schema()}


def sites() -> list[tuple[str, str, str, list[dict], str]]:
    """(site, role, system, tools, note); the model comes from the role's entry. Dynamic parts are left out."""
    out = []
    for a in sorted(names() | {FRONT_DOOR}):
        out.append((f"voice/{a}", "voice", system_prompt(a).text, tool_schemas(a), "full tool set; a step sends a subset"))
    for o in sorted(OBSERVERS):  # v001: the worktree registry has no active observer version
        out.append((f"observer/{o}", "observer", system_prompt(o, "v001").text, tool_schemas(o), "v001"))
    sa = system_preamble(studio_prompt())
    out.append(("builder/studio_assistant", "builder", sa, tool_schemas("studio_assistant"), "haiku default"))
    out.append(("builder/studio_assistant@sonnet", "builder:sonnet", sa, tool_schemas("studio_assistant"), "ALLOWED_MODELS also has sonnet-5-5"))
    for n, m in (("record_verdict", Verdict), ("record_claims", Claims), ("record_verdicts", ClaimVerdicts)):
        out.append((f"eval.judge/{n}", "eval.judge", "", [_judge_tool(n, m)], "no system; tool only"))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    res = []
    for site, role, system, tools, note in sites():
        sdk = make_sdk(role.split(":")[0])
        model = "claude-sonnet-5-5" if role.endswith(":sonnet") else sdk.resolved.model
        kw = {"system": system} if system else {}
        n = sdk.messages.count_tokens(model=model, tools=tools, messages=[{"role": "user", "content": "x"}], **kw).input_tokens
        res.append({"site": site, "model": model, "tokens": n, "min": MIN_TOKENS, "under": n < MIN_TOKENS, "note": note})
        print(f"{site:36}{model:20}{n:>7}  {'UNDER' if n < MIN_TOKENS else 'over'}  {note}")
    out = ap.parse_args().out
    if out:
        json.dump(res, open(out, "w"), indent=1)


if __name__ == "__main__":
    main()
