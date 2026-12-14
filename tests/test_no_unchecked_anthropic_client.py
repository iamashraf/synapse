"""A module that builds an Anthropic client itself must check ANTHROPIC_BASE_URL first: the SDK reads it on its own."""
import ast
from pathlib import Path
from scan_roots import python_files

ROOT = Path(__file__).resolve().parent.parent
BUILDERS = {"Anthropic", "AsyncAnthropic", "LLM"}
CHECKS = {"checked_anthropic_env", "require_clean_anthropic_env"}


def _called(tree):
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            yield f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def test_every_module_that_builds_an_anthropic_client_checks_the_environment():
    bad = []
    for d in ("synapse", "scripts"):
        for p in python_files(d):
            if "synapse/providers" in p.as_posix():
                continue
            names = list(_called(ast.parse(p.read_text())))
            if BUILDERS & set(names) and not CHECKS & set(names):
                bad.append(str(p.relative_to(ROOT)))
    assert not bad, bad
