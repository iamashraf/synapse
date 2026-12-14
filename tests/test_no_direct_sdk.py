"""Every model client is built in synapse/providers, from the role table; nothing else names a vendor SDK class or a model id."""
import ast
import re
from pathlib import Path
from scan_roots import python_files

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = {"Anthropic", "AsyncAnthropic", "OpenAI", "AsyncOpenAI"}


def _sources(*dirs):
    for d in dirs:
        for p in python_files(d):
            if "providers" not in p.relative_to(ROOT).parts[:2]:
                yield p


def _bad_calls(path: Path) -> list[str]:
    """Calls to a vendor client class, or to <name>.LLM where <name> is anthropic or openai (openai.STT/TTS are fine)."""
    out = []
    for n in ast.walk(ast.parse(path.read_text())):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            base = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
            if name in FORBIDDEN or (name == "LLM" and base in ("anthropic", "openai")):
                out.append(f"{path.relative_to(ROOT)}:{n.lineno} {base + '.' if base else ''}{name}")
    return out


def test_no_module_outside_providers_constructs_a_provider_sdk():
    bad = [b for p in _sources("synapse", "scripts") for b in _bad_calls(p)]
    assert bad == []


def test_the_scan_sees_a_direct_construction(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("import anthropic\nc = anthropic.AsyncAnthropic()\nl = openai.LLM(model='m')\nt = openai.TTS()\n")
    assert [b.split(" ")[1] for b in _bad_calls_in(f)] == ["anthropic.AsyncAnthropic", "openai.LLM"]


def _bad_calls_in(f: Path) -> list[str]:
    global ROOT
    old, ROOT = ROOT, f.parent
    try:
        return _bad_calls(f)
    finally:
        ROOT = old


def test_no_model_id_literal_outside_providers_and_config():
    # synapse/usage.py holds the built-in price table, which is keyed by model id
    pat = re.compile(r"""["'](claude-|gpt-)""")
    hits = [f"{p.relative_to(ROOT)}:{i}" for p in _sources("synapse") if p.name != "usage.py" for i, line in enumerate(p.read_text().splitlines(), 1)
            if pat.search(line)]
    assert hits == []
