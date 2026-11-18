"""Rewrite the stored passage blocks in tests/fixtures/grounding_cases.json from format_passages, keeping the file's layout.

Run after changing synapse/knowledge/quote.py: PYTHONPATH=. .venv/bin/python scripts/regen_grounding_fixture.py
"""
import json

from synapse.evals.grounding import CASES, load_cases, render_inputs

raw = CASES.read_text(encoding="utf-8")
for case in load_cases():
    old, new = case["prompt_inputs"]["passages"], render_inputs(case)["passages"]
    if old != new:
        raw = raw.replace(json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False))
CASES.write_text(raw, encoding="utf-8")
