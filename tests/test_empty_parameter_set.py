"""A parametrize over a repo glob that finds nothing must fail collection, not become one silent skip."""
import subprocess
import sys

from scan_roots import ROOT


def test_an_empty_parameter_set_fails_at_collection(tmp_path):
    (tmp_path / "test_empty.py").write_text("import pytest\n\n@pytest.mark.parametrize('f', [])\ndef test_each(f):\n    pass\n")
    r = subprocess.run([sys.executable, "-m", "pytest", "-c", str(ROOT / "pytest.ini"), "--rootdir", str(tmp_path), "-p", "no:cacheprovider",
                        "--collect-only", "-q", str(tmp_path / "test_empty.py")], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode != 0 and "Empty parameter set" in r.stdout + r.stderr
