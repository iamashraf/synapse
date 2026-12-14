"""scripts/test_fast.sh names its test files one by one: a rename or a deleted file fails here instead of dropping the file from the smoke tier."""
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from scan_roots import ROOT

SCRIPT = (ROOT / "scripts" / "test_fast.sh").read_text()
LISTED = re.findall(r"tests/\S+\.py", SCRIPT)


def test_the_smoke_tier_lists_files_and_no_name_globs():
    assert len(LISTED) >= 100 and len(LISTED) == len(set(LISTED))
    assert not [f for f in LISTED if re.search(r"[*?\[]", f)]
    assert not re.search(r"tests/\S*[*?]", SCRIPT)


def test_every_listed_file_exists():
    assert [f for f in LISTED if not (ROOT / f).is_file()] == []


def collect(args: list[str]) -> set[str]:
    """The test ids scripts/test_fast.sh collects with these extra arguments (a later -m replaces the script's own)."""
    env = {**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    out = subprocess.run(["sh", str(ROOT / "scripts/test_fast.sh"), "--collect-only", *args], cwd=ROOT, capture_output=True, text=True,
                         timeout=600, env=env).stdout
    return {line for line in out.splitlines() if "::" in line}


def test_the_ci_smoke_selection_holds_no_load_sensitive_and_no_needs_models_test(tmp_path):
    """pytest keeps only the last -m: the check collects with the arguments ci.yml passes, not with the script's text. No smoke file holds a
    needs_models test, so a probe file with one is collected beside them: its plain test must be selected and its needs_models test not."""
    ci = re.search(r"run: (scripts/test_fast\.sh.*)", (ROOT / ".github/workflows/ci.yml").read_text()).group(1)
    probe = tmp_path / "test_marks_probe.py"
    probe.write_text("import pytest\n\ndef test_probe_plain():\n    pass\n\n@pytest.mark.needs_models\ndef test_probe_models():\n    pass\n")
    selected = collect([*shlex.split(ci)[1:], str(probe)])
    # a file outside the rootdir has an empty path in its id: match the probe's test names
    assert {i.rpartition("::")[2] for i in selected} & {"test_probe_plain", "test_probe_models"} == {"test_probe_plain"}
    load = collect(["-m", "load_sensitive"])
    assert load, "no load_sensitive test in the smoke files: the check would pass for nothing"
    assert len(selected) > 1000 and not selected & load
